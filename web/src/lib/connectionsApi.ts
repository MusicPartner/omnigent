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
export const BACKEND_LABELS: Record<ConnectionBackend, string> = {
  generic: "Generic",
  litellm: "LiteLLM",
  archestra: "Archestra",
};

/** The only backend whose gateway reads a passthrough key. */
export const PASSTHROUGH_BACKEND: ConnectionBackend = "archestra";

/**
 * Whether harnesses of a connection may keep the person's own login and send a passthrough
 * key: a personal connection on Archestra (the server's `passthrough_capable_families`).
 */
export function passthroughCapable(backend: ConnectionBackend, shared: boolean): boolean {
  return backend === PASSTHROUGH_BACKEND && !shared;
}

export type WireApi = "chat" | "responses";

export interface ManagedConnectionModel {
  id: string;
  display_name?: string;
  /** The default of each harness in `harnesses`. */
  default?: boolean;
  wire_api?: WireApi;
  context_window?: number;
  vision?: boolean;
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
  /** The connection's harnesses this model suits, among those whose key listed it. */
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
  effective_models?: Partial<Record<ConnectionFamily, ManagedConnectionModel[]>>;
  model_allowlists?: ConnectionFamily[];
  harnesses: ConnectionFamily[];
  /** The harnesses that keep the person's own login and send the passthrough key. */
  passthrough_families: ConnectionFamily[];
  /** The masked inference API key, such as `****abcd`; `null` when none is stored. */
  api_key: string | null;
  /** The masked passthrough key (it only identifies the person to Archestra), or `null`. */
  passthrough_key: string | null;
  /** The masked reporting API key (model details and usage only), or `null`. */
  budget_key: string | null;
  auto_models?: AutoModelsStatus | null;
  /** Present after a key or gateway change: the sessions that used the old key. */
  sessions?: ConnectionSessionCounts;
}

export interface ManagedConnectionCreate {
  name: string;
  gateway_url: string;
  /** Needed while a served harness is not on passthrough. */
  api_key?: string;
  /** Needed while a served harness is on passthrough. */
  passthrough_key?: string;
  backend?: ConnectionBackend;
  route?: string;
  models?: ManagedConnectionModel[];
  model_allowlists?: ConnectionFamily[];
  harnesses?: ConnectionFamily[];
  /** A subset of `harnesses`; personal Archestra connections only. */
  passthrough_families?: ConnectionFamily[];
  budget_key?: string;
  shared?: boolean;
}

/** A partial update: a key left out is kept, a key set to `null` is removed. */
export type ManagedConnectionPatch = Partial<
  Omit<ManagedConnectionCreate, "shared" | "api_key" | "passthrough_key" | "budget_key"> & {
    api_key: string | null;
    passthrough_key: string | null;
    budget_key: string | null;
  }
>;

const JSON_HEADERS = { "Content-Type": "application/json" };

/**
 * One replacement key per field a connection patch sets, so a newer patch of the same field
 * supersedes a rate-limited retry of an older one instead of being undone by it.
 */
function patchReplaces(id: string, body: object): string[] {
  return Object.keys(body).map((field) => `managed-connection:${id}:${field}`);
}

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
    retryRateLimited: true,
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
    retryRateLimited: true,
    replaces: patchReplaces(id, body),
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
    { method: "POST", retryRateLimited: true },
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as ModelDiscovery;
}

/** Send one fixed prompt to one model with the inference API key; may cost tokens. */
export async function testManagedConnectionModel(
  id: string,
  model: string,
  api: ModelTestApi,
): Promise<ModelTestResult> {
  const res = await authenticatedFetch(`/v1/managed-connections/${encodeURIComponent(id)}/test`, {
    method: "POST",
    retryRateLimited: true,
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
    retryRateLimited: true,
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

/** The key a project's binding for one family writes under: a bind and a clear share it. */
function projectConnectionReplaces(projectId: string, family: ConnectionFamily): string {
  return `project:${projectId}:connection:${family}`;
}

/** Bind a project's connection for one harness family; returns the updated project. */
export async function setProjectConnection(
  projectId: string,
  family: ConnectionFamily,
  body: ProjectConnectionBody,
): Promise<ChangedProject> {
  const res = await authenticatedFetch(
    `/v1/projects/${encodeURIComponent(projectId)}/connections/${family}`,
    {
      method: "PUT",
      retryRateLimited: true,
      replaces: projectConnectionReplaces(projectId, family),
      headers: JSON_HEADERS,
      body: JSON.stringify(body),
    },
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
    {
      method: "DELETE",
      retryRateLimited: true,
      replaces: projectConnectionReplaces(projectId, family),
    },
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as ChangedProject;
}
