// Pure form logic for the connections UI: turning drafts into request bodies and stored
// project config into drafts. Kept out of the components so it is unit-testable.

import type {
  ConnectionBackend,
  ConnectionFamily,
  DiscoveredModel,
  ManagedConnection,
  ManagedConnectionCreate,
  ManagedConnectionModel,
  ManagedConnectionPatch,
  ProjectConnectionBody,
} from "./connectionsApi";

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
  for (const model of models) {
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

export interface ManagedConnectionDraft {
  name: string;
  gatewayUrl: string;
  backend: ConnectionBackend;
  route: string;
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
    gatewayUrl: "",
    backend: "generic",
    route: "",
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
  return {
    name: connection.name,
    gatewayUrl: connection.gateway_url,
    backend: connection.backend,
    route: connection.route,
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
  if (draft.harnesses.length === 0) return "Pick at least one harness.";
  if (mode === "create" && !draft.apiKey) return "Enter the API key.";
  if (original && !draft.apiKey && gatewayHostChanged(original, draft)) {
    return "The gateway is on another host: enter its API key.";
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
    route: draft.route.trim(),
    models: buildModelEntries(draft.models, draft.harnesses),
    harnesses: draft.harnesses,
  };
  if (draft.budgetKey) body.budget_key = draft.budgetKey;
  if (draft.shared) body.shared = true;
  return body;
}

/** The update body. Keys are sent only when replaced or removed; `shared` is never sent. */
export function buildPatchBody(draft: ManagedConnectionDraft): ManagedConnectionPatch {
  const body: ManagedConnectionPatch = {
    name: draft.name.trim(),
    gateway_url: draft.gatewayUrl.trim(),
    backend: draft.backend,
    route: draft.route.trim(),
    models: buildModelEntries(draft.models, draft.harnesses),
    harnesses: draft.harnesses,
  };
  if (draft.apiKey) body.api_key = draft.apiKey;
  if (draft.budgetKey) body.budget_key = draft.budgetKey;
  else if (draft.clearBudgetKey) body.budget_key = null;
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
