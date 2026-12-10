// Typed client for project and managed connections (behind the `project_connections`
// release flag). Keys are write-only: sent on create or update, returned only masked.

import { authenticatedFetch } from "./identity";
import type { Project } from "./projectsApi";
import { apiErrorFromResponse } from "./sessionsApi";

export type ConnectionFamily = "claude" | "codex" | "copilot";
export const CONNECTION_FAMILIES: readonly ConnectionFamily[] = ["claude", "codex", "copilot"];
export const FAMILY_LABELS: Record<ConnectionFamily, string> = {
  claude: "Claude",
  codex: "Codex",
  copilot: "Copilot",
};
/** Families with no harness configuration a project could name: managed connections only. */
export const MANAGED_ONLY_FAMILIES: ReadonlySet<ConnectionFamily> = new Set(["copilot"]);
/** What a managed connection does for Copilot, shown where Copilot can be chosen. */
export const COPILOT_CONNECTION_NOTE =
  "Copilot covers the Copilot SDK and the Copilot CLI agent: with a managed connection both " +
  "send their model calls to its gateway with its key (bring your own key). Without one they " +
  "use the user's GitHub Copilot sign-in.";

export const CONNECTION_BACKENDS = ["generic", "litellm", "archestra"] as const;
export type ConnectionBackend = (typeof CONNECTION_BACKENDS)[number];

/**
 * What the connection's key is: the inference key, or (Archestra, personal, Claude only)
 * a passthrough key that only names the person while Claude Code keeps its own login.
 */
export const CONNECTION_AUTH_MODES = ["virtual_key", "subscription_passthrough"] as const;
export type ConnectionAuthMode = (typeof CONNECTION_AUTH_MODES)[number];

/**
 * Families an Archestra connection can run on each person's own login, identified by that
 * person's passthrough key. Copilot is not one: a custom provider replaces its sign-in.
 */
export const OWN_LOGIN_FAMILIES: readonly ConnectionFamily[] = ["claude", "codex"];

export type WireApi = "chat" | "responses";

export interface ManagedConnectionModel {
  id: string;
  display_name?: string;
  /** The default of each harness in `harnesses`. */
  default?: boolean;
  wire_api?: WireApi;
  context_window?: number;
  /** The harnesses offered this model; absent means the ones its vendor family suits. */
  harnesses?: ConnectionFamily[];
  /** Picked by the server for a harness without configured models. */
  auto?: boolean;
}

/** The server's last automatic model pick for harnesses without configured models. */
export interface AutoModelsStatus {
  status: "ok" | "failed" | "unavailable";
  message: string;
  families: ConnectionFamily[];
  checked_at: number;
  /** Suitable models left out of the automatic list by the per-connection limit. */
  trimmed?: number;
}

/** A model the gateway lists, classified by the server. */
export interface DiscoveredModel {
  id: string;
  display_name: string | null;
  provider: string | null;
  backing_model: string | null;
  vendor_family: "openai" | "anthropic" | "google" | "other";
  wire_api: WireApi | null;
  tools: boolean | null;
  vision: boolean | null;
  reasoning: boolean | null;
  context_window: number | null;
  unusable: string | null;
  /** The connection's harnesses this model suits. */
  harnesses: ConnectionFamily[];
}

export interface ModelDiscovery {
  models: DiscoveredModel[];
  warnings: string[];
  /** Configured models the gateway no longer lists. */
  unlisted: string[];
  suggested_defaults: Partial<Record<ConnectionFamily, string>>;
}

/** `messages` is the Anthropic Messages call Claude Code makes. */
export type ModelTestApi = "responses" | "chat" | "messages";

export interface ModelTestResult {
  ok: boolean;
  api: ModelTestApi;
  model: string;
  path: string;
  status: number | null;
  reason: "ok" | "auth" | "access" | "not_served" | "rejected" | "gateway_error" | "unreachable";
  output?: string;
  error?: string;
  latency_ms?: number;
}

/** How a connection change touched the sessions that used the connection. */
export interface ConnectionSessionCounts {
  affected: number;
  restarted: number;
  stopped: number;
  kept_running: number;
}

/** A sentence for a toast, or "" when no session used the connection. */
export function sessionsNotice(counts: ConnectionSessionCounts | undefined): string {
  if (!counts || counts.affected === 0) return "";
  const parts = [
    counts.restarted > 0 && `${counts.restarted} restarted`,
    counts.stopped > 0 && `${counts.stopped} stopped`,
    counts.kept_running > 0 && `${counts.kept_running} still running on the old key`,
  ].filter(Boolean);
  return `${counts.affected} session${counts.affected === 1 ? "" : "s"} used it: ${parts.join(", ")}.`;
}

/** A managed connection as the server returns it: keys appear only masked. */
export interface ManagedConnection {
  id: string;
  name: string;
  scope: "personal" | "shared";
  gateway_url: string;
  backend: ConnectionBackend;
  route: string;
  /** The URL discovery, tests and sessions call: gateway URL plus the effective route. */
  base_url?: string;
  models: ManagedConnectionModel[];
  harnesses: ConnectionFamily[];
  /** The masked inference API key, such as `****abcd`; never the key itself. */
  api_key: string | null;
  /** The masked reporting API key (model details and usage only), or `null`. */
  budget_key: string | null;
  /** Absent from an older server, which only knows `virtual_key`. */
  auth_mode?: ConnectionAuthMode;
  /** Families that run on each session owner's own login; absent from an older server. */
  own_login?: ConnectionFamily[];
  /** The origin a person's passthrough key is stored for, such as `https://gateway.example.com`. */
  gateway_origin?: string;
  auto_models?: AutoModelsStatus | null;
  /** Present after a key or gateway change: the sessions that used the old key. */
  sessions?: ConnectionSessionCounts;
}

export interface ManagedConnectionCreate {
  name: string;
  gateway_url: string;
  api_key: string;
  backend?: ConnectionBackend;
  route?: string;
  models?: ManagedConnectionModel[];
  harnesses?: ConnectionFamily[];
  budget_key?: string;
  shared?: boolean;
  auth_mode?: ConnectionAuthMode;
  own_login?: ConnectionFamily[];
}

/** A partial update: a key left out is kept, `budget_key: null` clears it. */
export type ManagedConnectionPatch = Partial<
  Omit<ManagedConnectionCreate, "shared" | "budget_key"> & { budget_key: string | null }
>;

const JSON_HEADERS = { "Content-Type": "application/json" };

/** The caller's own and shared connections; `null` when the server offers no routes or cipher. */
export async function listManagedConnections(): Promise<ManagedConnection[] | null> {
  const res = await authenticatedFetch("/v1/managed-connections");
  if (res.status === 404) return null;
  if (!res.ok) throw await apiErrorFromResponse(res);
  return ((await res.json()) as { data: ManagedConnection[] }).data;
}

export async function createManagedConnection(
  body: ManagedConnectionCreate,
): Promise<ManagedConnection> {
  const res = await authenticatedFetch("/v1/managed-connections", {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify(body),
  });
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as ManagedConnection;
}

export async function updateManagedConnection(
  id: string,
  body: ManagedConnectionPatch,
): Promise<ManagedConnection> {
  const res = await authenticatedFetch(`/v1/managed-connections/${encodeURIComponent(id)}`, {
    method: "PATCH",
    headers: JSON_HEADERS,
    body: JSON.stringify(body),
  });
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as ManagedConnection;
}

/** What the connection's gateway serves. Read-only: the server sends no completion. */
export async function discoverManagedConnectionModels(id: string): Promise<ModelDiscovery> {
  const res = await authenticatedFetch(
    `/v1/managed-connections/${encodeURIComponent(id)}/discover`,
    { method: "POST" },
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as ModelDiscovery;
}

/** Send one fixed prompt to one model through the connection; may cost tokens. */
export async function testManagedConnectionModel(
  id: string,
  model: string,
  api: ModelTestApi,
): Promise<ModelTestResult> {
  const res = await authenticatedFetch(`/v1/managed-connections/${encodeURIComponent(id)}/test`, {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ model, api, confirm: true }),
  });
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as ModelTestResult;
}

export async function deleteManagedConnection(
  id: string,
): Promise<ConnectionSessionCounts | undefined> {
  const res = await authenticatedFetch(`/v1/managed-connections/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
  if (!res.ok) throw await apiErrorFromResponse(res);
  return ((await res.json()) as { sessions?: ConnectionSessionCounts }).sessions;
}

/** The signed-in person's own passthrough key for one Archestra gateway; the key is masked. */
export interface PassthroughKey {
  id: string;
  gateway_origin: string;
  key: string | null;
  /** Present after a change: the person's own sessions that used the old key. */
  sessions?: ConnectionSessionCounts;
}

const PASSTHROUGH_KEYS_URL = "/v1/connection-passthrough-keys";

/** The caller's own passthrough keys; empty when the server does not offer them. */
export async function listPassthroughKeys(): Promise<PassthroughKey[]> {
  const res = await authenticatedFetch(PASSTHROUGH_KEYS_URL);
  if (res.status === 404) return [];
  if (!res.ok) throw await apiErrorFromResponse(res);
  return ((await res.json()) as { data: PassthroughKey[] }).data;
}

/** Store or replace the caller's own passthrough key for a gateway. */
export async function setPassthroughKey(gatewayUrl: string, key: string): Promise<PassthroughKey> {
  const res = await authenticatedFetch(PASSTHROUGH_KEYS_URL, {
    method: "PUT",
    headers: JSON_HEADERS,
    body: JSON.stringify({ gateway_url: gatewayUrl, key }),
  });
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as PassthroughKey;
}

export async function deletePassthroughKey(
  id: string,
): Promise<ConnectionSessionCounts | undefined> {
  const res = await authenticatedFetch(`${PASSTHROUGH_KEYS_URL}/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
  if (!res.ok) throw await apiErrorFromResponse(res);
  return ((await res.json()) as { sessions?: ConnectionSessionCounts }).sessions;
}

/** What a project stores for one harness family (the body of the PUT route). */
export interface ProjectConnectionBody {
  source: "harness-native" | "managed";
  codex_profile?: string;
  claude_settings?: string;
  enforce?: boolean;
  models?: string[];
  isolate_config?: boolean;
  connection_id?: string;
}

/** A project as returned by a connection change, with the sessions a dropped connection touched. */
export type ChangedProject = Project & { connection_sessions?: ConnectionSessionCounts };

/** Bind a project's connection for one harness family; returns the updated project. */
export async function setProjectConnection(
  projectId: string,
  family: ConnectionFamily,
  body: ProjectConnectionBody,
): Promise<ChangedProject> {
  const res = await authenticatedFetch(
    `/v1/projects/${encodeURIComponent(projectId)}/connections/${family}`,
    { method: "PUT", headers: JSON_HEADERS, body: JSON.stringify(body) },
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as ChangedProject;
}

/** Remove a project's connection for one harness family (idempotent). */
export async function clearProjectConnection(
  projectId: string,
  family: ConnectionFamily,
): Promise<ChangedProject> {
  const res = await authenticatedFetch(
    `/v1/projects/${encodeURIComponent(projectId)}/connections/${family}`,
    { method: "DELETE" },
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as ChangedProject;
}
