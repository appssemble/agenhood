import type { Credential } from "../api/types";

// Mirror of the backend's _DRIVER_SUBSCRIPTION_PROVIDERS, by provider.
const SUBSCRIPTION_AGENTS: Record<string, string> = {
  anthropic: "Claude Code",
  openai: "Codex and OpenCode",
  antigravity: "Antigravity",
};

export interface ProviderGroup {
  provider: string;
  credentials: Credential[];
}

/** Credentials by provider, keeping the order the API returned. */
export function groupByProvider(credentials: Credential[]): ProviderGroup[] {
  const groups = new Map<string, Credential[]>();
  for (const c of credentials) groups.set(c.provider, [...(groups.get(c.provider) ?? []), c]);
  return [...groups].map(([provider, creds]) => ({ provider, credentials: creds }));
}

/** Which agents follow a provider's order, and what the others use. */
export function orderHint({ provider, credentials }: ProviderGroup): string {
  if (credentials.length < 2) return "";
  const agents = SUBSCRIPTION_AGENTS[provider];
  if (!agents) return "Tasks use the first one that works";
  const verb = agents.includes(" and ") ? "use" : "uses";
  const first = `${agents} ${verb} the first one that works`;
  if (provider === "antigravity") return first;
  const hasKey = credentials.some((c) => c.auth_method === "api_key");
  return `${first}. Other agents ${hasKey ? "always use" : "need"} an API key`;
}

export function moved<T>(items: T[], from: number, to: number): T[] {
  const next = [...items];
  next.splice(to, 0, ...next.splice(from, 1));
  return next;
}
