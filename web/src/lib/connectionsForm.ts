// Pure form logic for the connections UI: turning drafts into request bodies and stored
// project config into drafts. Kept out of the components so it is unit-testable.

import type {
  ConnectionAuthMode,
  ConnectionBackend,
  ConnectionFamily,
  DiscoveredModel,
  ManagedConnection,
  ManagedConnectionCreate,
  ManagedConnectionModel,
  ManagedConnectionPatch,
  PassthroughKey,
  ProjectConnectionBody,
} from "./connectionsApi";
import { FAMILY_LABELS, OWN_LOGIN_FAMILIES } from "./connectionsApi";

/** Model ids from a text box: one per line or comma separated, blanks and repeats dropped. */
export function parseModelIds(text: string): string[] {
  const ids = text
    .split(/[\n,]/)
    .map((id) => id.trim())
    .filter(Boolean);
  return [...new Set(ids)];
}

/** The harnesses a model suits by its name, as the server classifies an untagged entry. */
export function inferModelFamilies(id: string): ConnectionFamily[] {
  const name = (id.split(/[/:]/).pop() ?? id).toLowerCase();
  if (/^(gpt-|chatgpt-|o\d+(-|$)|codex-)/.test(name)) return ["codex", "copilot"];
  if (name.startsWith("claude-")) return ["claude", "copilot"];
  if (name.startsWith("gemini-")) return ["copilot"];
  return ["claude", "codex", "copilot"];
}

/** One model row of the connection form: which harnesses use it and which it is the default of. */
export interface DraftModel {
  id: string;
  harnesses: ConnectionFamily[];
  defaults: ConnectionFamily[];
  /** Picked by the server; the form never sends it back, so the server refills or drops it. */
  auto: boolean;
  details: Pick<ManagedConnectionModel, "display_name" | "wire_api" | "context_window">;
}

function modelDetails(model: {
  display_name?: string | null;
  wire_api?: ManagedConnectionModel["wire_api"] | null;
  context_window?: number | null;
}): DraftModel["details"] {
  const details: DraftModel["details"] = {};
  if (model.display_name) details.display_name = model.display_name;
  if (model.wire_api) details.wire_api = model.wire_api;
  if (model.context_window) details.context_window = model.context_window;
  return details;
}

/** Stored entries as form rows, one per model id. */
export function draftModelsFromConnection(models: readonly ManagedConnectionModel[]): DraftModel[] {
  const rows = new Map<string, DraftModel>();
  // The server refills automatic harnesses; a row that has configured ones must not absorb them.
  const configured = new Set(models.filter((m) => m.auto !== true).map((m) => m.id));
  for (const model of models) {
    if (model.auto === true && configured.has(model.id)) continue;
    const families = model.harnesses?.length ? model.harnesses : inferModelFamilies(model.id);
    const row = rows.get(model.id) ?? {
      id: model.id,
      harnesses: [],
      defaults: [],
      auto: model.auto === true,
      details: modelDetails(model),
    };
    row.harnesses = [...new Set([...row.harnesses, ...families])];
    if (model.default) row.defaults = [...new Set([...row.defaults, ...families])];
    rows.set(model.id, row);
  }
  return [...rows.values()];
}

/** The `models` a save sends: chosen rows only, for the connection's harnesses, a default each. */
export function buildModelEntries(
  rows: readonly DraftModel[],
  allowed: readonly ConnectionFamily[],
): ManagedConnectionModel[] {
  const entries: ManagedConnectionModel[] = [];
  for (const row of rows) {
    if (row.auto) continue;
    const used = row.harnesses.filter((family) => allowed.includes(family));
    const defaults = used.filter((family) => row.defaults.includes(family));
    const others = used.filter((family) => !row.defaults.includes(family));
    // `default` covers all of an entry's harnesses, so a partial default needs two entries.
    if (defaults.length > 0) {
      entries.push({ id: row.id, ...row.details, harnesses: defaults, default: true });
    }
    if (others.length > 0) entries.push({ id: row.id, ...row.details, harnesses: others });
  }
  return entries;
}

function chosen(row: DraftModel): DraftModel {
  return { ...row, auto: false };
}

/** Turn a harness on or off for one model; turning it off also drops that default. */
export function toggleModelHarness(
  rows: readonly DraftModel[],
  id: string,
  family: ConnectionFamily,
  on: boolean,
): DraftModel[] {
  return rows.map((row) => {
    if (row.id !== id) return row;
    return chosen({
      ...row,
      harnesses: on
        ? [...new Set([...row.harnesses, family])]
        : row.harnesses.filter((f) => f !== family),
      defaults: on ? row.defaults : row.defaults.filter((f) => f !== family),
    });
  });
}

/** Make one model the default of a harness (and use it there); the previous default stays in use. */
export function setDefaultModel(
  rows: readonly DraftModel[],
  id: string,
  family: ConnectionFamily,
): DraftModel[] {
  return rows.map((row) => {
    if (row.id === id) {
      return chosen({
        ...row,
        harnesses: [...new Set([...row.harnesses, family])],
        defaults: [...new Set([...row.defaults, family])],
      });
    }
    return row.defaults.includes(family)
      ? { ...row, defaults: row.defaults.filter((f) => f !== family) }
      : row;
  });
}

/** Add a model by id, offered to the connection's harnesses its name suits. */
export function addDraftModel(
  rows: readonly DraftModel[],
  id: string,
  harnesses: readonly ConnectionFamily[],
): DraftModel[] {
  const trimmed = id.trim();
  if (!trimmed || rows.some((row) => row.id === trimmed)) return [...rows];
  const families = inferModelFamilies(trimmed).filter((family) => harnesses.includes(family));
  return [...rows, { id: trimmed, harnesses: families, defaults: [], auto: false, details: {} }];
}

/**
 * Rows after a discovery: every listed model appears (unchosen ones unticked), chosen rows
 * keep their choice, and after a non-empty listing chosen rows the gateway no longer lists
 * are dropped and reported, so the next Save removes them.
 */
export function mergeDiscovery(
  rows: readonly DraftModel[],
  discovered: readonly DiscoveredModel[],
): { rows: DraftModel[]; removed: string[] } {
  const listed = new Map(discovered.map((model) => [model.id, model]));
  const removed =
    listed.size > 0
      ? rows.filter((row) => !row.auto && row.harnesses.length > 0 && !listed.has(row.id))
      : [];
  const kept = rows
    .filter((row) => listed.size === 0 || listed.has(row.id))
    .map((row) => {
      const model = listed.get(row.id);
      return model ? { ...row, details: { ...modelDetails(model), ...row.details } } : row;
    });
  const known = new Set(kept.map((row) => row.id));
  for (const model of discovered) {
    if (known.has(model.id)) continue;
    kept.push({
      id: model.id,
      harnesses: [],
      defaults: [],
      auto: false,
      details: modelDetails(model),
    });
  }
  return { rows: kept, removed: removed.map((row) => row.id) };
}

export const AUTH_MODE_LABELS: Record<ConnectionAuthMode, string> = {
  virtual_key: "API key",
  subscription_passthrough: "Claude subscription (your own login)",
};
export const AUTH_MODE_HINTS: Record<ConnectionAuthMode, string> = {
  virtual_key:
    "The server holds an inference key mapped to an Anthropic API key (or other providers).",
  subscription_passthrough:
    "Claude Code keeps your own claude.ai login on your host; the server holds only your " +
    "personal Archestra passthrough key, which names you. Claude only; Discover and Test " +
    "cannot run from the server.",
};
/**
 * How one harness gets model access on an Archestra connection: the connection's key, each
 * person's own login (their passthrough key), or for Claude on a personal connection the
 * stored form where the connection's key is its owner's passthrough key.
 */
export type FamilyAccess = "virtual_key" | "own_login" | "subscription_passthrough";
export const FAMILY_ACCESS_LABELS: Record<FamilyAccess, string> = {
  virtual_key: "API key (the connection's key)",
  own_login: "Own login (each person's passthrough key)",
  subscription_passthrough: "Claude subscription (your key on this connection)",
};
export const OWN_LOGIN_HINT =
  "Each person's sessions keep that person's own login on their host. Archestra identifies " +
  "them by the passthrough key they store under Your passthrough keys; a person without " +
  "one cannot start a session.";

/** What the access choice of *family* means, shown under its select. */
export function familyAccessHint(access: FamilyAccess): string {
  if (access === "own_login") return OWN_LOGIN_HINT;
  return AUTH_MODE_HINTS[access];
}

/** The choices offered for *family*: the stored-key subscription form is Claude, personal only. */
export function familyAccessChoices(
  draft: ManagedConnectionDraft,
  family: ConnectionFamily,
): FamilyAccess[] {
  const choices: FamilyAccess[] = ["virtual_key", "own_login"];
  if (family === "claude" && !draft.shared) choices.push("subscription_passthrough");
  return choices;
}

/** The families whose access the form asks about: own-login capable ones the draft serves. */
export function familyAccessRows(draft: ManagedConnectionDraft): ConnectionFamily[] {
  if (draft.backend !== "archestra") return [];
  return OWN_LOGIN_FAMILIES.filter((family) => draft.harnesses.includes(family));
}

export function familyAccess(
  draft: ManagedConnectionDraft,
  family: ConnectionFamily,
): FamilyAccess {
  if (family === "claude" && draft.authMode === "subscription_passthrough") {
    return "subscription_passthrough";
  }
  return draft.ownLogin.includes(family) ? "own_login" : "virtual_key";
}

/** The draft after an access change of one family. */
export function withFamilyAccess(
  draft: ManagedConnectionDraft,
  family: ConnectionFamily,
  access: FamilyAccess,
): ManagedConnectionDraft {
  if (access === "subscription_passthrough") {
    return { ...withAuthMode(draft, "subscription_passthrough"), ownLogin: [] };
  }
  const others = draft.ownLogin.filter((f) => f !== family);
  return {
    ...draft,
    authMode: family === "claude" ? "virtual_key" : draft.authMode,
    ownLogin: access === "own_login" ? [...others, family] : others,
  };
}

/** The own-login families a save sends: only ones the draft still serves, on Archestra. */
export function draftOwnLogin(draft: ManagedConnectionDraft): ConnectionFamily[] {
  if (draft.backend !== "archestra" || draft.authMode === "subscription_passthrough") return [];
  return OWN_LOGIN_FAMILIES.filter(
    (family) => draft.ownLogin.includes(family) && draft.harnesses.includes(family),
  );
}

/** One gateway the viewer has, or needs, a passthrough key for. */
export interface PassthroughKeyRow {
  origin: string;
  /** The stored key, or `null` when the viewer has none for this gateway. */
  stored: PassthroughKey | null;
  /** Names of the connections that run a harness on own login through this gateway. */
  connections: string[];
  families: ConnectionFamily[];
}

/** The gateways of own-login connections the viewer can use, then any other stored keys. */
export function passthroughKeyRows(
  connections: readonly ManagedConnection[],
  keys: readonly PassthroughKey[],
): PassthroughKeyRow[] {
  const rows = new Map<string, PassthroughKeyRow>();
  const row = (origin: string) => {
    const found = rows.get(origin) ?? { origin, stored: null, connections: [], families: [] };
    rows.set(origin, found);
    return found;
  };
  for (const connection of connections) {
    const ownLogin = connection.own_login ?? [];
    if (ownLogin.length === 0 || !connection.gateway_origin) continue;
    const entry = row(connection.gateway_origin);
    entry.connections.push(connection.name);
    entry.families = OWN_LOGIN_FAMILIES.filter(
      (family) => entry.families.includes(family) || ownLogin.includes(family),
    );
  }
  for (const key of keys) row(key.gateway_origin).stored = key;
  return [...rows.values()].sort((a, b) => a.origin.localeCompare(b.origin));
}

/** What a person is told about one gateway's key: who needs it, and what happens without it. */
export function passthroughKeyHint(row: PassthroughKeyRow): string {
  if (row.connections.length === 0) return "No connection you can use needs this key now.";
  const harnesses = row.families.map((family) => FAMILY_LABELS[family]).join(" and ");
  const names = row.connections.join(", ");
  const needed = `${names} runs ${harnesses} on your own login.`;
  return row.stored
    ? needed
    : `${needed} Add your Archestra passthrough key for this gateway: without it those sessions are refused.`;
}

export const PASSTHROUGH_KEY_LABEL = "Passthrough virtual key";
export const PASSTHROUGH_KEY_HINT =
  "Your personal Archestra passthrough virtual key. It identifies you to Archestra and is not " +
  "a Claude credential; your claude.ai login never reaches Omnigent.";

export const INFERENCE_KEY_LABEL = "Inference API key";
export const REPORTING_KEY_LABEL = "Reporting API key";
export const INFERENCE_KEY_HINT =
  "A virtual chat key used for model discovery and inference. It is not a personal platform " +
  "key. Discover, Test and every session use it.";

/** What the optional reporting key is on each backend; it never authenticates inference. */
export function reportingKeyHint(backend: ConnectionBackend): string {
  const never = "It never replaces the inference API key.";
  if (backend === "archestra") {
    return `Optional. An Archestra personal platform API key, used only for model details and usage. ${never}`;
  }
  if (backend === "litellm") {
    return `Optional. A LiteLLM user-owned Management key, used only for usage reporting. ${never}`;
  }
  return `Optional. Used only for usage reporting. ${never}`;
}

/** The Archestra model router; the server also uses it for an empty Archestra route. */
export const ARCHESTRA_ROUTE = "/v1/model-router";

/** The route an Archestra form starts with: none when the gateway URL already names a /v1 path. */
export function archestraDefaultRoute(gatewayUrl: string): string {
  let path: string;
  try {
    path = new URL(gatewayUrl.trim()).pathname;
  } catch {
    path = "";
  }
  return /\/v1(\/|$)/.test(path) ? "" : ARCHESTRA_ROUTE;
}

/** A stored Archestra route split into the model-router route and its agent ID, if any. */
export function splitArchestraRoute(route: string): { route: string; agentId: string } {
  const prefix = `${ARCHESTRA_ROUTE}/`;
  const rest = route.startsWith(prefix) ? route.slice(prefix.length) : "";
  if (!rest || rest.includes("/")) return { route, agentId: "" };
  try {
    return { route: ARCHESTRA_ROUTE, agentId: decodeURIComponent(rest) };
  } catch {
    return { route, agentId: "" };
  }
}

/** The route a save sends: an Archestra agent ID extends the model-router route. */
export function draftRoute(draft: ManagedConnectionDraft): string {
  const route = draft.route.trim();
  const agentId = draft.agentId.trim();
  if (draft.backend !== "archestra" || !agentId) return route;
  return `${route}/${encodeURIComponent(agentId)}`;
}

/** The URL the draft's sessions would call, as the server derives it. */
export function draftInferenceUrl(draft: ManagedConnectionDraft): string {
  const base = draft.gatewayUrl.trim().replace(/\/+$/, "");
  const route =
    draftRoute(draft) || (draft.backend === "archestra" ? archestraDefaultRoute(base) : "");
  return base + route;
}

/** Whether the draft changes what Discover and Test call, which use the saved connection. */
export function gatewayDraftUnsaved(
  original: ManagedConnection,
  draft: ManagedConnectionDraft,
): boolean {
  const saved = draftFromConnection(original);
  return (
    draft.gatewayUrl.trim() !== saved.gatewayUrl ||
    draft.backend !== saved.backend ||
    draftRoute(draft) !== draftRoute(saved) ||
    Boolean(draft.apiKey || draft.budgetKey) ||
    draft.clearBudgetKey
  );
}

/** The draft after a backend change: Archestra prefills its model-router route. */
export function withBackend(
  draft: ManagedConnectionDraft,
  backend: ConnectionBackend,
): ManagedConnectionDraft {
  if (backend === "archestra" && !draft.route.trim()) {
    return { ...draft, backend, route: archestraDefaultRoute(draft.gatewayUrl) };
  }
  if (backend !== "archestra" && draft.backend === "archestra") {
    const route = draft.route.trim() === ARCHESTRA_ROUTE ? "" : draft.route;
    // Only Archestra reads a person's passthrough key.
    return { ...draft, backend, route, agentId: "", ownLogin: [] };
  }
  return { ...draft, backend };
}

/** The draft after an auth mode change: a subscription connection serves Claude only. */
export function withAuthMode(
  draft: ManagedConnectionDraft,
  authMode: ConnectionAuthMode,
): ManagedConnectionDraft {
  return authMode === "subscription_passthrough"
    ? { ...draft, authMode, harnesses: ["claude"] }
    : { ...draft, authMode };
}

export interface ManagedConnectionDraft {
  name: string;
  authMode: ConnectionAuthMode;
  /** Families that run on each person's own login (Archestra only). */
  ownLogin: ConnectionFamily[];
  gatewayUrl: string;
  backend: ConnectionBackend;
  route: string;
  /** Archestra only: the agent whose model router the connection calls. */
  agentId: string;
  models: DraftModel[];
  harnesses: ConnectionFamily[];
  shared: boolean;
  /** Typed key. Empty on edit means "keep the stored key". */
  apiKey: string;
  budgetKey: string;
  /** Edit only: remove the stored budget key. */
  clearBudgetKey: boolean;
}

export function emptyManagedDraft(): ManagedConnectionDraft {
  return {
    name: "",
    authMode: "virtual_key",
    ownLogin: [],
    gatewayUrl: "",
    backend: "generic",
    route: "",
    agentId: "",
    models: [],
    harnesses: ["claude", "codex"],
    shared: false,
    apiKey: "",
    budgetKey: "",
    clearBudgetKey: false,
  };
}

/** A draft for editing: the keys stay empty, so they are only sent when replaced. */
export function draftFromConnection(connection: ManagedConnection): ManagedConnectionDraft {
  const archestra = connection.backend === "archestra";
  const { route, agentId } = archestra
    ? splitArchestraRoute(connection.route || archestraDefaultRoute(connection.gateway_url))
    : { route: connection.route, agentId: "" };
  return {
    name: connection.name,
    authMode: connection.auth_mode ?? "virtual_key",
    ownLogin: [...(connection.own_login ?? [])],
    gatewayUrl: connection.gateway_url,
    backend: connection.backend,
    route,
    agentId,
    models: draftModelsFromConnection(connection.models),
    harnesses: [...connection.harnesses],
    shared: connection.scope === "shared",
    apiKey: "",
    budgetKey: "",
    clearBudgetKey: false,
  };
}

function gatewayOrigin(url: string): string {
  try {
    // `origin` lowercases the host and drops a default port.
    return new URL(url.trim()).origin;
  } catch {
    return url.trim().toLowerCase();
  }
}

/** Whether an edit moves the connection to another gateway host, which needs that host's key. */
export function gatewayHostChanged(original: ManagedConnection, draft: ManagedConnectionDraft) {
  return gatewayOrigin(original.gateway_url) !== gatewayOrigin(draft.gatewayUrl);
}

/** The first problem that stops a draft being saved, or `null`. */
export function managedDraftProblem(
  draft: ManagedConnectionDraft,
  mode: "create" | "edit",
  original?: ManagedConnection,
): string | null {
  if (!draft.name.trim()) return "Enter a name.";
  if (!/^https?:\/\//i.test(draft.gatewayUrl.trim())) {
    return "The gateway URL must start with http:// or https://.";
  }
  if (draft.route.trim() && !draft.route.trim().startsWith("/")) {
    return "The route must start with /.";
  }
  if (
    draft.backend === "archestra" &&
    draft.agentId.trim() &&
    draft.route.trim() !== ARCHESTRA_ROUTE
  ) {
    return `An agent ID needs the ${ARCHESTRA_ROUTE} route.`;
  }
  if (draft.harnesses.length === 0) return "Pick at least one harness.";
  if (draft.authMode === "subscription_passthrough") {
    if (draft.backend !== "archestra") return "A Claude subscription connection needs Archestra.";
    if (draft.shared) return "A Claude subscription connection is personal, not shared.";
  }
  if (mode === "create" && !draft.apiKey) {
    return draft.authMode === "subscription_passthrough"
      ? "Enter your passthrough virtual key."
      : "Enter the inference API key.";
  }
  if (original && !draft.apiKey && gatewayHostChanged(original, draft)) {
    return "The gateway is on another host: enter its inference API key.";
  }
  return null;
}

/** The create request. `shared` is sent only when set, so a non-admin never names it. */
export function buildCreateBody(draft: ManagedConnectionDraft): ManagedConnectionCreate {
  const body: ManagedConnectionCreate = {
    name: draft.name.trim(),
    gateway_url: draft.gatewayUrl.trim(),
    api_key: draft.apiKey,
    backend: draft.backend,
    route: draftRoute(draft),
    models: buildModelEntries(draft.models, draft.harnesses),
    harnesses: draft.harnesses,
  };
  if (draft.budgetKey) body.budget_key = draft.budgetKey;
  if (draft.shared) body.shared = true;
  // Sent only when set, so a server without the field still accepts a plain create.
  if (draft.authMode !== "virtual_key") body.auth_mode = draft.authMode;
  const ownLogin = draftOwnLogin(draft);
  if (ownLogin.length > 0) body.own_login = ownLogin;
  return body;
}

/** The update body. Keys are sent only when replaced or removed; `shared` is never sent. */
export function buildPatchBody(
  draft: ManagedConnectionDraft,
  original?: ManagedConnection,
): ManagedConnectionPatch {
  const body: ManagedConnectionPatch = {
    name: draft.name.trim(),
    gateway_url: draft.gatewayUrl.trim(),
    backend: draft.backend,
    route: draftRoute(draft),
    models: buildModelEntries(draft.models, draft.harnesses),
    harnesses: draft.harnesses,
  };
  if (draft.apiKey) body.api_key = draft.apiKey;
  if (draft.budgetKey) body.budget_key = draft.budgetKey;
  else if (draft.clearBudgetKey) body.budget_key = null;
  const ownLogin = draftOwnLogin(draft);
  const stored = original?.own_login ?? [];
  // Sent when changed, also emptied: the server refuses it next to the subscription form.
  if (ownLogin.join() !== OWN_LOGIN_FAMILIES.filter((f) => stored.includes(f)).join()) {
    body.own_login = ownLogin;
  }
  if (draft.authMode !== (original?.auth_mode ?? "virtual_key")) body.auth_mode = draft.authMode;
  return body;
}

/** One harness family's binding as stored under a project's `connections`. */
export interface ProjectConnectionView {
  source: "harness-native" | "managed";
  codexProfile: string | null;
  claudeSettings: string | null;
  enforce: boolean;
  isolateConfig: boolean;
  models: string[];
  connectionId: string | null;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

/** The project's binding for a family, or `null` when it has none. */
export function readProjectConnection(
  config: object | null | undefined,
  family: ConnectionFamily,
): ProjectConnectionView | null {
  const connections = asRecord((config as Record<string, unknown> | null | undefined)?.connections);
  const raw = asRecord(connections?.[family]);
  if (raw === null) return null;
  const text = (value: unknown) => (typeof value === "string" && value ? value : null);
  const models = Array.isArray(raw.models)
    ? raw.models.filter((model): model is string => typeof model === "string")
    : [];
  return {
    source: raw.source === "managed" ? "managed" : "harness-native",
    codexProfile: text(raw.codex_profile),
    claudeSettings: text(raw.claude_settings),
    enforce: raw.enforce !== false,
    isolateConfig: raw.isolate_config !== false,
    models,
    connectionId: text(raw.connection_id),
  };
}

export type ProjectConnectionChoice = "none" | "native" | "managed";

export interface ProjectConnectionDraft {
  choice: ProjectConnectionChoice;
  /** Codex profile name or Claude settings file path, by family. */
  reference: string;
  connectionId: string;
  enforce: boolean;
  isolateConfig: boolean;
  modelsText: string;
  defaultModel: string | null;
}

export function draftFromProjectConnection(
  view: ProjectConnectionView | null,
  family: ConnectionFamily,
): ProjectConnectionDraft {
  if (view === null) {
    return {
      choice: "none",
      reference: "",
      connectionId: "",
      enforce: true,
      isolateConfig: true,
      modelsText: "",
      defaultModel: null,
    };
  }
  return {
    choice: view.source === "managed" ? "managed" : "native",
    reference: (family === "codex" ? view.codexProfile : view.claudeSettings) ?? "",
    connectionId: view.connectionId ?? "",
    enforce: view.enforce,
    isolateConfig: view.isolateConfig,
    modelsText: view.models.join("\n"),
    // The stored list puts the default first.
    defaultModel: view.models[0] ?? null,
  };
}

/** The first problem that stops a binding being saved, or `null`. */
export function projectConnectionProblem(draft: ProjectConnectionDraft): string | null {
  if (draft.choice === "native" && !draft.reference.trim()) return "Enter a value.";
  if (draft.choice === "managed" && !draft.connectionId) return "Pick a connection.";
  return null;
}

/** The PUT body for a draft that is not "none". */
export function buildProjectConnectionBody(
  draft: ProjectConnectionDraft,
  family: ConnectionFamily,
): ProjectConnectionBody {
  if (draft.choice === "managed") {
    return { source: "managed", connection_id: draft.connectionId, enforce: draft.enforce };
  }
  const ids = parseModelIds(draft.modelsText);
  // The server takes the default first.
  const defaultId =
    draft.defaultModel !== null && ids.includes(draft.defaultModel) ? draft.defaultModel : null;
  const models = defaultId === null ? ids : [defaultId, ...ids.filter((id) => id !== defaultId)];
  const body: ProjectConnectionBody = {
    source: "harness-native",
    enforce: draft.enforce,
    isolate_config: draft.isolateConfig,
  };
  if (family === "codex") body.codex_profile = draft.reference.trim();
  else body.claude_settings = draft.reference.trim();
  if (models.length > 0) body.models = models;
  return body;
}
