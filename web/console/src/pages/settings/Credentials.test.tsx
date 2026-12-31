import { describe, it, expect } from "vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "../../test/server";
import { renderWithProviders } from "../../test/render";
import Credentials from "./Credentials";

describe("Credentials", () => {
  it("shows provider + last-4 only, never a secret", async () => {
    server.use(http.get("/v1/credentials", () => HttpResponse.json({ credentials: [
      { id: "cred_1", provider: "anthropic", last4: "8f3a", created_by: "Davis", created_at: "t" },
    ] })));
    renderWithProviders(<Credentials />);
    expect(await screen.findByText(/8f3a/)).toBeInTheDocument();
    expect(screen.getAllByText("Anthropic").length).toBeGreaterThan(0);
  });

  it("sets a credential by POSTing provider + api_key", async () => {
    server.use(http.get("/v1/credentials", () => HttpResponse.json({ credentials: [] })));
    let body: any = null;
    server.use(http.post("/v1/credentials", async ({ request }) => { body = await request.json(); return HttpResponse.json({ id: "cred_9", provider: body.provider, last4: "xxxx", created_by: "Davis", created_at: "t" }); }));
    renderWithProviders(<Credentials />);
    await userEvent.click(await screen.findByRole("button", { name: /Add API key/i }));
    await userEvent.type(await screen.findByLabelText(/API key/i), "sk-ant-secret");
    await userEvent.click(screen.getByRole("button", { name: /Save credential/i }));
    await waitFor(() => expect(body).toMatchObject({ provider: "anthropic", api_key: "sk-ant-secret" }));
  });

  it("shows auth method + status badges and an account tail for subscriptions", async () => {
    server.use(http.get("/v1/credentials", () => HttpResponse.json({ credentials: [
      { id: "cred_1", provider: "openai", auth_method: "oauth_subscription", status: "active",
        last4: null, account_tail: "5678", expires_at: "2026-06-04T12:00:00Z",
        created_by: "Davis", created_at: "t" },
    ] })));
    renderWithProviders(<Credentials />);
    expect(await screen.findByText(/5678/)).toBeInTheDocument();
    expect(screen.getAllByText(/subscription/i).length).toBeGreaterThan(0);
  });

  it("starts the ChatGPT device flow and shows the user code", async () => {
    server.use(http.get("/v1/credentials", () => HttpResponse.json({ credentials: [] })));
    server.use(http.post("/v1/credentials/oauth/openai/start", () => HttpResponse.json({
      connection_id: "oac_1", user_code: "ABCD-1234",
      verification_uri: "https://auth.openai.com/codex/device",
      verification_uri_complete: "https://auth.openai.com/codex/device?u=ABCD-1234",
      expires_in: 900, interval: 5,
    })));
    server.use(http.get("/v1/credentials/oauth/openai/connections/oac_1", () =>
      HttpResponse.json({ connection_id: "oac_1", status: "connected", error: null, credential_id: "cred_9" })));
    renderWithProviders(<Credentials />);
    await userEvent.click(await screen.findByRole("button", { name: /Connect ChatGPT/i }));
    expect(await screen.findByText("ABCD-1234")).toBeInTheDocument();
  });

  it("hides Antigravity when the deployment can't connect it", async () => {
    server.use(http.get("/v1/credentials", () => HttpResponse.json({ credentials: [] })));
    server.use(http.get("/v1/credentials/providers", () => HttpResponse.json({
      providers: [{ id: "openai", label: "OpenAI" }], subscriptions: ["anthropic", "openai"],
    })));
    renderWithProviders(<Credentials />);
    await userEvent.click(await screen.findByRole("button", { name: /Add API key/i }));
    expect(await screen.findByText("OpenAI")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Connect Antigravity/i })).not.toBeInTheDocument();
  });

  it.each([
    ["anthropic", /Connect Claude Code/i],
    ["antigravity", /Connect Antigravity/i],
  ])("connects %s by pasting back the code", async (provider, button) => {
    server.use(http.get("/v1/credentials", () => HttpResponse.json({ credentials: [] })));
    server.use(http.get("/v1/credentials/providers", () => HttpResponse.json({
      providers: [], subscriptions: ["anthropic", "openai", "antigravity"],
    })));
    let body: any = null;
    server.use(http.post(`/v1/credentials/oauth/${provider}/start`, () => HttpResponse.json(
      { connection_id: "oac_1", authorize_url: "https://example.com/authorize" }, { status: 201 })));
    server.use(http.post(`/v1/credentials/oauth/${provider}/complete`, async ({ request }) => {
      body = await request.json();
      return HttpResponse.json({ connection_id: "oac_1", status: "connected", credential_id: "cred_1", error: null });
    }));
    renderWithProviders(<Credentials />);
    await userEvent.click(await screen.findByRole("button", { name: button }));
    expect(await screen.findByRole("link", { name: /to authorize/i })).toHaveAttribute("href", "https://example.com/authorize");
    const warning = screen.queryByText(/may suspend/i);
    if (provider === "antigravity") expect(warning).toBeInTheDocument();
    else expect(warning).not.toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Authorization code"), " the-code ");
    await userEvent.click(screen.getByRole("button", { name: /^Connect$/ }));
    await waitFor(() => expect(body).toEqual({ connection_id: "oac_1", code: "the-code" }));
    await waitFor(() => expect(screen.queryByLabelText("Authorization code")).not.toBeInTheDocument());
  });

  describe("order of preference", () => {
    const cred = (id: string, over: object = {}) => ({
      id, provider: "anthropic", auth_method: "oauth_subscription", status: "active", label: null,
      last4: null, account_tail: id, expires_at: null, created_by: "Davis", created_at: "t", ...over,
    });
    const key = (id: string, over: object = {}) =>
      cred(id, { auth_method: "api_key", last4: id, account_tail: null, ...over });

    function setup(credentials: any[], reply?: () => Response) {
      let current = credentials;
      const orders: any[] = [];
      server.use(http.get("/v1/credentials", () => HttpResponse.json({ credentials: current })));
      server.use(http.put("/v1/credentials/order", async ({ request }) => {
        const body: any = await request.json();
        orders.push(body);
        if (reply) return reply();
        const moved = body.credential_ids.map((id: string) => current.find((c) => c.id === id));
        current = [...moved, ...current.filter((c) => c.provider !== body.provider)];
        return HttpResponse.json({ credentials: current });
      }));
      renderWithProviders(<Credentials />);
      return orders;
    }
    const shown = () => screen.getAllByTestId("credential-row").map((r) => r.getAttribute("data-id"));

    it("moves a credential up with the arrow and saves the provider's whole order", async () => {
      const orders = setup([cred("sub1"), cred("sub2"), key("key1"), key("oa", { provider: "openai" })]);
      const row = (await screen.findAllByTestId("credential-row"))[2];
      await userEvent.click(within(row).getByRole("button", { name: "Move up" }));
      await waitFor(() => expect(orders).toEqual([
        { provider: "anthropic", credential_ids: ["sub1", "key1", "sub2"] },
      ]));
      expect(shown()).toEqual(["sub1", "key1", "sub2", "oa"]);
    });

    it("reorders by dragging, only inside one provider", async () => {
      const orders = setup([cred("sub1"), key("key1"), cred("o1", { provider: "openai" }), key("o2", { provider: "openai" })]);
      const rows = await screen.findAllByTestId("credential-row");
      fireEvent.dragStart(rows[1]);
      fireEvent.drop(rows[2]);
      expect(orders).toEqual([]);
      fireEvent.dragStart(rows[1]);
      fireEvent.dragOver(rows[0]);
      fireEvent.drop(rows[0]);
      await waitFor(() => expect(orders).toEqual([
        { provider: "anthropic", credential_ids: ["key1", "sub1"] },
      ]));
    });

    it("puts the old order back when saving fails", async () => {
      setup([cred("sub1"), key("key1")], () => HttpResponse.json(
        { error: { code: "credentials_changed", message: "Reload and try again." } }, { status: 409 }));
      await userEvent.click((await screen.findAllByRole("button", { name: "Move down" }))[0]);
      expect(await screen.findByText("Reload and try again.")).toBeInTheDocument();
      await waitFor(() => expect(shown()).toEqual(["sub1", "key1"]));
    });

    it("has nothing to order for a single credential", async () => {
      setup([key("key1")]);
      await screen.findByTestId("credential-row");
      expect(screen.queryByRole("button", { name: /Move/ })).not.toBeInTheDocument();
    });

    it("explains which agents follow the order", async () => {
      setup([cred("sub1"), key("key1")]);
      expect(await screen.findByText(/Claude Code uses the first one that works/)).toBeInTheDocument();
    });

    it("renames a subscription", async () => {
      setup([cred("sub1")]);
      let body: any = null;
      server.use(http.patch("/v1/credentials/sub1", async ({ request }) => {
        body = await request.json();
        return HttpResponse.json(cred("sub1", { label: body.label }));
      }));
      await userEvent.click(await screen.findByRole("button", { name: "Rename" }));
      await userEvent.type(screen.getByLabelText("Credential name"), "Team plan{Enter}");
      await waitFor(() => expect(body).toEqual({ label: "Team plan" }));
      await waitFor(() => expect(screen.queryByLabelText("Credential name")).not.toBeInTheDocument());
    });

    it("does not warn about failing tasks when another credential remains", async () => {
      setup([cred("sub1"), key("key1")]);
      await userEvent.click((await screen.findAllByRole("button", { name: "Remove" }))[0]);
      expect(await screen.findByText(/Tasks will use the next one in the list/)).toBeInTheDocument();
    });
  });
});
