// Pure form logic for the connections UI: turning drafts into request bodies and stored
// project config into drafts. Kept out of the components so it is unit-testable.

import type {
  ConnectionBackend,
  ConnectionFamily,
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

/**
 * Model entries for a managed connection. An entry that already exists keeps its other
 * fields (display name, wire API, context window); the default flag follows `defaultId`.
 */
export function buildModels(
  ids: readonly string[],
  defaultId: string | null,
  existing: readonly ManagedConnectionModel[] = [],
): ManagedConnectionModel[] {
  const byId = new Map(existing.map((model) => [model.id, model]));
  return ids.map((id) => {
    const { default: _previous, ...rest } = byId.get(id) ?? { id };
    return id === defaultId ? { ...rest, default: true } : rest;
  });
}

export interface ManagedConnectionDraft {
  name: string;
  gatewayUrl: string;
  backend: ConnectionBackend;
  route: string;
  modelsText: string;
  defaultModel: string | null;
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
    modelsText: "",
    defaultModel: null,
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
    modelsText: connection.models.map((model) => model.id).join("\n"),
    defaultModel: connection.models.find((model) => model.default)?.id ?? null,
    harnesses: [...connection.harnesses],
    shared: connection.scope === "shared",
    apiKey: "",
    budgetKey: "",
    clearBudgetKey: false,
  };
}

function draftModels(
  draft: ManagedConnectionDraft,
  existing: readonly ManagedConnectionModel[] = [],
): ManagedConnectionModel[] {
  const ids = parseModelIds(draft.modelsText);
  const defaultId =
    draft.defaultModel !== null && ids.includes(draft.defaultModel) ? draft.defaultModel : null;
  return buildModels(ids, defaultId, existing);
}

function gatewayOrigin(url: string): string {
  try {
    // `origin` lowercases the host and drops a default port.
    return new URL(url.trim()).origin;
  } catch {
    return url.trim().toLowerCase();
  }
}

/**
 * Whether an edit points the connection at another gateway host. The server then needs
 * that gateway's API key and drops the stored budget key, so neither is sent elsewhere.
 */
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
    models: draftModels(draft),
    harnesses: draft.harnesses,
  };
  if (draft.budgetKey) body.budget_key = draft.budgetKey;
  if (draft.shared) body.shared = true;
  return body;
}

/**
 * The update request. Keys go only when replaced (or the budget key is removed); the
 * scope of an existing connection cannot change, so `shared` is never sent.
 */
export function buildPatchBody(
  draft: ManagedConnectionDraft,
  original: ManagedConnection,
): ManagedConnectionPatch {
  const body: ManagedConnectionPatch = {
    name: draft.name.trim(),
    gateway_url: draft.gatewayUrl.trim(),
    backend: draft.backend,
    route: draft.route.trim(),
    models: draftModels(draft, original.models),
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
