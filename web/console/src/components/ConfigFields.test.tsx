import { describe, it, expect, vi } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "../test/server";
import { renderWithProviders } from "../test/render";
import { ConfigFields } from "./ConfigFields";
import type { DriverCapabilities, Template } from "../api/types";

const vanillaMeta = {
  driver_template: { driver: "vanilla", default_system_prompt: "", available_tools: ["read_file"], tools_user_editable: true, supports_context: true },
  available_tool_specs: [{ name: "read_file", description: "", input_schema: {}, requires_image_feature: null }],
} as unknown as Template;
const opencodeMeta = {
  driver_template: { driver: "opencode", default_system_prompt: "", available_tools: [], tools_user_editable: false, supports_context: false },
  available_tool_specs: [],
} as unknown as Template;
const apiMeta = {
  driver_template: { driver: "api", default_system_prompt: "", available_tools: [], tools_user_editable: false, supports_context: false },
  available_tool_specs: [],
} as unknown as Template;
const codexMeta = {
  driver_template: {
    driver: "codex", default_system_prompt: "", supports_context: true, tools_user_editable: true,
    available_tools: ["web_search", "image_generation", "view_image", "multi_agent", "goals"],
    default_tools: ["web_search"],
  },
  available_tool_specs: [
    { name: "web_search", description: "", input_schema: {}, requires_image_feature: null },
    { name: "image_generation", description: "", input_schema: {}, requires_image_feature: null },
    { name: "view_image", description: "", input_schema: {}, requires_image_feature: null },
    { name: "multi_agent", description: "", input_schema: {}, requires_image_feature: null },
    { name: "goals", description: "", input_schema: {}, requires_image_feature: null },
  ],
} as unknown as Template;

// Builds a vanillaMeta variant carrying explicit capability flags, so tests can
// exercise the capability-driven gate independent of the legacy driver-name fallback.
function withCapabilities(capabilities: Partial<DriverCapabilities>): Template {
  return { ...vanillaMeta, capabilities } as unknown as Template;
}

const baseValue = {
  driver: "vanilla", model: "claude-sonnet-4-6", system_prompt: "", system_prompt_mode: "augment" as const,
  tools: [] as string[], context: { variables: {}, text: null, files: [] }, skills: [] as string[], mcp_servers: [] as string[],
};

function models() {
  server.use(http.get("/v1/models", () => HttpResponse.json({ models: [
    { id: "claude-sonnet-4-6", provider: "anthropic", label: "claude-sonnet-4-6", category: "api_key", drivers: ["vanilla", "opencode"], available: true, requires: [] },
  ] })));
}

describe("ConfigFields", () => {
  it("shows the tool picker for a vanilla driver", async () => {
    models();
    renderWithProviders(<ConfigFields value={baseValue} driverMeta={vanillaMeta} enabledSkills={[]} enabledMcpServers={[]} onPatch={vi.fn()} />);
    expect(await screen.findByLabelText("read_file")).toBeInTheDocument();
  });

  it("toggles a tool through onPatch", async () => {
    models();
    const onPatch = vi.fn();
    renderWithProviders(<ConfigFields value={baseValue} driverMeta={vanillaMeta} enabledSkills={[]} enabledMcpServers={[]} onPatch={onPatch} />);
    await userEvent.click(await screen.findByLabelText("read_file"));
    expect(onPatch).toHaveBeenCalledWith({ tools: ["read_file"] });
  });

  it("renders titled section cards", async () => {
    models();
    renderWithProviders(<ConfigFields value={baseValue} driverMeta={vanillaMeta} enabledSkills={[]} enabledMcpServers={[]} onPatch={vi.fn()} />);
    expect(await screen.findByText("Model")).toBeInTheDocument();
    expect(screen.getByText("System prompt")).toBeInTheDocument();
    expect(screen.getByText("Tools")).toBeInTheDocument();
    expect(screen.getByText("Standing context")).toBeInTheDocument();
    // the prompt-mode control lives in the System prompt card header
    expect(screen.getByText("Augment")).toBeInTheDocument();
  });

  it("hides tools/context and shows skills for opencode", async () => {
    models();
    const oc = { ...baseValue, driver: "opencode" };
    renderWithProviders(<ConfigFields value={oc} driverMeta={opencodeMeta} enabledSkills={[{ id: "skl_1", name: "git-release", description: "", enabled: true, source_type: "inline", created_at: null, updated_at: null }]} enabledMcpServers={[]} onPatch={vi.fn()} />);
    await waitFor(() => expect(screen.getByText(/manages its own tools and context/i)).toBeInTheDocument());
    expect(screen.queryByLabelText("read_file")).not.toBeInTheDocument();
    expect(screen.getByLabelText("git-release")).toBeInTheDocument();
  });

  it("hides tools, skills, and MCP sections for the api driver", async () => {
    models();
    const api = { ...baseValue, driver: "api" };
    renderWithProviders(
      <ConfigFields value={api} driverMeta={apiMeta} enabledSkills={[{ id: "skl_1", name: "git-release", description: "", enabled: true, source_type: "inline", created_at: null, updated_at: null }]} enabledMcpServers={[{ id: "mcp_1", name: "linear", description: "Linear MCP", url: "https://m", auth_type: "bearer" as const, auth_header_name: null, secret_set: true, enabled: true, created_at: null, updated_at: null }]} onPatch={vi.fn()} />,
    );
    await screen.findByText("Model");
    expect(screen.queryByText("Tools")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("read_file")).not.toBeInTheDocument();
    expect(screen.queryByText("Skills")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("git-release")).not.toBeInTheDocument();
    expect(screen.queryByText("MCP servers")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("linear")).not.toBeInTheDocument();
  });

  it("toggles an MCP server into config.mcp_servers", async () => {
    models();
    const onPatch = vi.fn();
    const oc = { ...baseValue, driver: "opencode" };
    renderWithProviders(
      <ConfigFields
        value={oc}
        driverMeta={opencodeMeta}
        enabledSkills={[]}
        enabledMcpServers={[{ id: "mcp_1", name: "linear", description: "Linear MCP", url: "https://m", auth_type: "bearer" as const, auth_header_name: null, secret_set: true, enabled: true, created_at: null, updated_at: null }]}
        onPatch={onPatch}
      />,
    );
    await userEvent.click(screen.getByLabelText("linear"));
    expect(onPatch).toHaveBeenCalledWith({ mcp_servers: ["mcp_1"] });
  });

  it("shows skills and MCP pickers for vanilla when capabilities allow", async () => {
    models();
    renderWithProviders(
      <ConfigFields
        value={baseValue}
        driverMeta={withCapabilities({ supports_skills: true, supports_mcp: true })}
        enabledSkills={[]}
        enabledMcpServers={[]}
        onPatch={vi.fn()}
      />,
    );
    expect(await screen.findByText("Skills")).toBeInTheDocument();
    expect(screen.getByText("MCP servers")).toBeInTheDocument();
  });

  it("hides skills and MCP pickers for vanilla when capabilities deny", async () => {
    models();
    renderWithProviders(
      <ConfigFields
        value={baseValue}
        driverMeta={withCapabilities({ supports_skills: false, supports_mcp: false })}
        enabledSkills={[]}
        enabledMcpServers={[]}
        onPatch={vi.fn()}
      />,
    );
    await screen.findByText("Model");
    expect(screen.queryByText("Skills")).not.toBeInTheDocument();
    expect(screen.queryByText(/MCP servers/)).not.toBeInTheDocument();
  });

  it("shows the codex tool picker with its default tool checked", async () => {
    models();
    const onPatch = vi.fn();
    const codex = { ...baseValue, driver: "codex", tools: ["web_search"] };
    renderWithProviders(<ConfigFields value={codex} driverMeta={codexMeta} enabledSkills={[]} enabledMcpServers={[]} onPatch={onPatch} />);
    expect(await screen.findByLabelText("web_search")).toBeInTheDocument();
    expect(screen.getByLabelText("image_generation")).toBeInTheDocument();
    expect(screen.getByLabelText("view_image")).toBeInTheDocument();
    expect(screen.getByLabelText("multi_agent")).toBeInTheDocument();
    expect(screen.getByLabelText("goals")).toBeInTheDocument();
    expect(screen.getByLabelText("web_search")).toBeChecked();
    expect(screen.getByLabelText("image_generation")).not.toBeChecked();
    await userEvent.click(screen.getByLabelText("image_generation"));
    expect(onPatch).toHaveBeenCalledWith({ tools: ["web_search", "image_generation"] });
  });

  it("falls back to the legacy driver list when capabilities are absent", async () => {
    models();
    const oc = { ...baseValue, driver: "opencode" };
    renderWithProviders(
      <ConfigFields value={oc} driverMeta={opencodeMeta} enabledSkills={[]} enabledMcpServers={[]} onPatch={vi.fn()} />,
    );
    expect(await screen.findByText("Skills")).toBeInTheDocument();
    expect(screen.getByText("MCP servers")).toBeInTheDocument();
  });

  it.each([["opus", true], ["fable", false]])("fast mode on %s mentions Opus 5.5: %s", async (model, shown) => {
    server.use(http.get("/v1/models", () => HttpResponse.json({ models: [
      { id: model, provider: "anthropic", label: model, category: "api_key", drivers: ["claude-code"], available: true, requires: [], speeds: ["fast"] },
    ] })));
    renderWithProviders(<ConfigFields value={{ ...baseValue, driver: "claude-code", model }} driverMeta={opencodeMeta} enabledSkills={[]} enabledMcpServers={[]} onPatch={vi.fn()} showDriverFlags />);
    expect(await screen.findByRole("switch", { name: "Fast" })).toBeInTheDocument();
    expect(screen.queryByText(/Runs Opus 5\.5/) !== null).toBe(shown);
  });

  it.each([
    ["antigravity", "augment" as const, false],
    ["antigravity", "replace" as const, true],
    ["codex", "augment" as const, true],
  ])("%s on %s: prompt mode choice shown = %s", async (driver, system_prompt_mode, shown) => {
    models();
    renderWithProviders(<ConfigFields value={{ ...baseValue, driver, system_prompt_mode }} driverMeta={opencodeMeta} enabledSkills={[]} enabledMcpServers={[]} onPatch={vi.fn()} />);
    expect(await screen.findByLabelText("System prompt")).toBeInTheDocument();
    expect(screen.queryByText("Augment") !== null).toBe(shown);
  });
});
