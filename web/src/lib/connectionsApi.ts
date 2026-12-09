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

export interface ManagedConnectionModel {
  id: string;
  display_name?: string;
  default?: boolean;
  wire_api?: "chat" | "responses";
  context_window?: number;
}

/** A managed connection as the server returns it: keys appear only masked. */
export interface ManagedConnection {
  id: string;
  name: string;
  scope: "personal" | "shared";
  gateway_url: string;
  backend: ConnectionBackend;
  route: string;
  models: ManagedConnectionModel[];
  harnesses: ConnectionFamily[];
  /** Masked key such as `****abcd`; never the key itself. */
  api_key: string | null;
  budget_key: string | null;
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

export async function deleteManagedConnection(id: string): Promise<void> {
  const res = await authenticatedFetch(`/v1/managed-connections/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
  if (!res.ok) throw await apiErrorFromResponse(res);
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

/** Bind a project's connection for one harness family; returns the updated project. */
export async function setProjectConnection(
  projectId: string,
  family: ConnectionFamily,
  body: ProjectConnectionBody,
): Promise<Project> {
  const res = await authenticatedFetch(
    `/v1/projects/${encodeURIComponent(projectId)}/connections/${family}`,
    { method: "PUT", headers: JSON_HEADERS, body: JSON.stringify(body) },
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as Project;
}

/** Remove a project's connection for one harness family (idempotent). */
export async function clearProjectConnection(
  projectId: string,
  family: ConnectionFamily,
): Promise<Project> {
  const res = await authenticatedFetch(
    `/v1/projects/${encodeURIComponent(projectId)}/connections/${family}`,
    { method: "DELETE" },
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as Project;
}
