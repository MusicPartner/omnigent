// Pure form logic for the connections UI: turning drafts into request bodies and stored
// project config into drafts. Kept out of the components so it is unit-testable.

import {
  CONNECTION_FAMILIES,
  FAMILY_LABELS,
  passthroughCapable,
  type ConnectionBackend,
  type ConnectionFamily,
  type DiscoveredModel,
  type ManagedConnection,
  type ManagedConnectionCreate,
  type ManagedConnectionModel,
  type ManagedConnectionPatch,
  type ModelTestApi,
  type ProjectConnectionBody,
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
  details: Pick<ManagedConnectionModel, "display_name" | "wire_api" | "context_window" | "vision">;
}

function modelDetails(model: {
  display_name?: string | null;
  wire_api?: ManagedConnectionModel["wire_api"] | null;
  context_window?: number | null;
  vision?: boolean | null;
}): DraftModel["details"] {
  const details: DraftModel["details"] = {};
  if (model.display_name) details.display_name = model.display_name;
  if (model.wire_api) details.wire_api = model.wire_api;
  if (model.context_window) details.context_window = model.context_window;
  if (typeof model.vision === "boolean") details.vision = model.vision;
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
 * are dropped and reported, so the next Save removes them. A row chosen for a harness whose
 * models were not listed (one on passthrough) was added by hand and stays.
 *
 * @param listedFamilies The harnesses the inference key lists; absent means all of them.
 */
export function mergeDiscovery(
  rows: readonly DraftModel[],
  discovered: readonly DiscoveredModel[],
  listedFamilies?: readonly ConnectionFamily[],
): { rows: DraftModel[]; removed: string[] } {
  const listed = new Map(discovered.map((model) => [model.id, model]));
  const byHand = (row: DraftModel) =>
    listedFamilies !== undefined && row.harnesses.some((f) => !listedFamilies.includes(f));
  const gone = (row: DraftModel) => listed.size > 0 && !listed.has(row.id) && !byHand(row);
  const removed = rows.filter((row) => !row.auto && row.harnesses.length > 0 && gone(row));
  const kept = rows
    .filter((row) => !gone(row))
    .map((row) => {
      const model = listed.get(row.id);
      if (!model) return row;
      const details = { ...modelDetails(model), ...row.details };
      if (model.vision !== null) details.vision = model.vision;
      return { ...row, details };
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

export const PASSTHROUGH_KEY_LABEL = "Passthrough key";
export const INFERENCE_KEY_LABEL = "Inference API key";
export const REPORTING_KEY_LABEL = "Reporting API key";

/** The API names a model's wire API and a test show; a model's wire API is one of the first two. */
export const MODEL_API_LABELS: Record<ModelTestApi, string> = {
  responses: "Responses API",
  chat: "Chat API",
  messages: "Anthropic Messages (Claude Code)",
};

/** Harness names for display, such as "Claude, Codex". */
export function harnessNames(families: readonly ConnectionFamily[]): string {
  return families.map((family) => FAMILY_LABELS[family]).join(", ");
}

function inFamilyOrder(families: readonly ConnectionFamily[]): ConnectionFamily[] {
  return CONNECTION_FAMILIES.filter((family) => families.includes(family));
}

function sameFamilies(a: readonly ConnectionFamily[], b: readonly ConnectionFamily[]): boolean {
  return inFamilyOrder(a).join() === inFamilyOrder(b).join();
}

/** The harnesses of the draft that keep the person's own login and send the passthrough key. */
export function passthroughUsers(draft: ManagedConnectionDraft): ConnectionFamily[] {
  return draft.harnesses.filter((family) => draft.passthroughFamilies.includes(family));
}

/** The harnesses of the draft that send the inference API key. */
export function inferenceUsers(draft: ManagedConnectionDraft): ConnectionFamily[] {
  return draft.harnesses.filter((family) => !draft.passthroughFamilies.includes(family));
}

/** Whether the form offers passthrough: a personal Archestra connection with a harness. */
export function passthroughOffered(draft: ManagedConnectionDraft): boolean {
  return passthroughCapable(draft.backend, draft.shared) && draft.harnesses.length > 0;
}

/** The draft with these harnesses; one that is dropped also leaves passthrough. */
export function withHarnesses(
  draft: ManagedConnectionDraft,
  harnesses: readonly ConnectionFamily[],
): ManagedConnectionDraft {
  const served = inFamilyOrder(harnesses);
  return {
    ...draft,
    harnesses: served,
    passthroughFamilies: draft.passthroughFamilies.filter((family) => served.includes(family)),
  };
}

/** The draft with these harnesses on passthrough, among the ones it serves. */
export function withPassthroughFamilies(
  draft: ManagedConnectionDraft,
  families: readonly ConnectionFamily[],
): ManagedConnectionDraft {
  const ticked = inFamilyOrder(families).filter((family) => draft.harnesses.includes(family));
  return { ...draft, passthroughFamilies: ticked };
}

/** The draft shared or personal; a shared connection has no passthrough. */
export function withShared(draft: ManagedConnectionDraft, shared: boolean): ManagedConnectionDraft {
  return { ...draft, shared, passthroughFamilies: shared ? [] : draft.passthroughFamilies };
}

/** What the passthrough key is for, and why it is not a credential. */
export function passthroughKeyHint(users: readonly ConnectionFamily[]): string {
  const action = users.length === 1 ? "keeps" : "keep";
  return `Used by ${harnessNames(users)}, which ${action} your own sign-in on this machine; the key only identifies you to Archestra.`;
}

/** What the connection's own key is for: the harnesses that send it, or none. */
export function inferenceKeyHint(users: readonly ConnectionFamily[]): string {
  return users.length > 0 ? `Used by ${harnessNames(users)}` : UNUSED_KEY_HINT;
}

/** A stored key that no harness uses, as when every harness is on passthrough. */
export const UNUSED_KEY_HINT = "Not used: every harness uses the passthrough key.";

/**
 * Whether the optional reporting key applies. The server reads it for the model details of
 * an Archestra discovery and for LiteLLM usage reporting, both next to the inference key.
 */
export function reportingKeyApplies(draft: ManagedConnectionDraft): boolean {
  return reportingBackend(draft.backend) && inferenceUsers(draft).length > 0;
}

/** Whether the form shows the reporting key: where it applies, or stored on such a backend. */
export function reportingKeyShown(
  draft: ManagedConnectionDraft,
  storedBudgetKey: string | null,
): boolean {
  return (
    reportingKeyApplies(draft) || (reportingBackend(draft.backend) && storedBudgetKey !== null)
  );
}

function reportingBackend(backend: ConnectionBackend): boolean {
  return backend === "archestra" || backend === "litellm";
}

/** What the optional reporting key is on each backend; it never authenticates inference. */
export function reportingKeyHint(backend: ConnectionBackend): string {
  const never = "It never replaces the inference API key.";
  if (backend === "archestra") {
    return `An Archestra personal platform API key, used only for model details in Discover. ${never}`;
  }
  if (backend === "litellm") {
    return `A LiteLLM user-owned Management key, used only for usage reporting. ${never}`;
  }
  return `Used only for usage reporting. ${never}`;
}

/** "Claude, Codex: your own sign-in · Copilot: Inference API key" for a list row. */
export function keySummary(connection: ManagedConnection): string {
  const passthrough = connection.harnesses.filter((family) =>
    connection.passthrough_families.includes(family),
  );
  const inference = connection.harnesses.filter((family) => !passthrough.includes(family));
  return [
    passthrough.length > 0 && `${harnessNames(passthrough)}: your own sign-in`,
    inference.length > 0 && `${harnessNames(inference)}: ${INFERENCE_KEY_LABEL}`,
  ]
    .filter(Boolean)
    .join(" · ");
}

/** "no models", "1 model added" or "3 models added" for the distinct ids of a connection. */
export function modelCountLabel(models: readonly ManagedConnectionModel[]): string {
  const count = new Set(models.map((model) => model.id)).size;
  if (count === 0) return "no models";
  return `${count} model${count === 1 ? "" : "s"} added`;
}

/** The automatic-model families still on the inference key; a stored result can predate a change. */
export function autoModelFamilies(connection: ManagedConnection): ConnectionFamily[] {
  const families = connection.auto_models?.families ?? [];
  return families.filter((family) => !connection.passthrough_families.includes(family));
}

/** "Claude", "Claude and Codex" or "Claude, Codex and Copilot". */
function harnessNamesAnd(families: readonly ConnectionFamily[]): string {
  const labels = families.map((family) => FAMILY_LABELS[family]);
  const last = labels.pop();
  return labels.length > 0 ? `${labels.join(", ")} and ${last}` : (last ?? "");
}

/** Where the warning shows: the connection list, or the edit form above its models table. */
export type AutoModelWarningPlace = "list" | "form";

/**
 * The warning for the harnesses of a connection with no automatic model, or `null` when there is
 * none. Built from the families, not the stored message: that can name families this connection
 * does not have. The next step points at the models table only in the form, where it is below.
 */
export function autoModelWarning(
  connection: ManagedConnection,
  place: AutoModelWarningPlace,
): string | null {
  const families = autoModelFamilies(connection);
  if (connection.auto_models?.status === "ok" || families.length === 0) return null;
  const several = families.length > 1;
  const subject = harnessNamesAnd(families);
  const nextStep =
    place === "list"
      ? ". Edit the connection and add a model to choose one."
      : "; add a model below to choose one.";
  return (
    `${subject} ${several ? "have" : "has"} no automatic model on this connection: the gateway ` +
    "lists no suitable model or could not be reached. " +
    `${several ? "They use their own defaults" : `${subject} uses its own default`}${nextStep}`
  );
}

/** Whether every harness of a connection keeps its own sign-in: no inference key is used. */
export function passthroughOnly(connection: ManagedConnection): boolean {
  return (
    connection.harnesses.length > 0 &&
    connection.harnesses.every((family) => connection.passthrough_families.includes(family))
  );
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
    draft.clearBudgetKey ||
    // Each harness is listed with the key its saved passthrough choice names.
    !sameFamilies(draft.harnesses, saved.harnesses) ||
    !sameFamilies(passthroughUsers(draft), passthroughUsers(saved))
  );
}

/**
 * The draft after a backend change: Archestra prefills its model-router route, and only
 * Archestra keeps passthrough.
 */
export function withBackend(
  draft: ManagedConnectionDraft,
  backend: ConnectionBackend,
): ManagedConnectionDraft {
  const passthroughFamilies = passthroughCapable(backend, draft.shared)
    ? draft.passthroughFamilies
    : [];
  if (backend === "archestra" && !draft.route.trim()) {
    return {
      ...draft,
      backend,
      passthroughFamilies,
      route: archestraDefaultRoute(draft.gatewayUrl),
    };
  }
  if (backend !== "archestra" && draft.backend === "archestra") {
    const route = draft.route.trim() === ARCHESTRA_ROUTE ? "" : draft.route;
    return { ...draft, backend, passthroughFamilies, route, agentId: "" };
  }
  return { ...draft, backend, passthroughFamilies };
}

export interface ManagedConnectionDraft {
  name: string;
  gatewayUrl: string;
  backend: ConnectionBackend;
  route: string;
  /** Archestra only: the agent whose model router the connection calls. */
  agentId: string;
  models: DraftModel[];
  modelAllowlists?: ConnectionFamily[];
  harnesses: ConnectionFamily[];
  /** The harnesses that keep the person's own login; a subset of `harnesses`. */
  passthroughFamilies: ConnectionFamily[];
  shared: boolean;
  /** Typed keys. Empty on edit means "keep the stored key". */
  apiKey: string;
  passthroughKey: string;
  budgetKey: string;
  /** Edit only: remove the stored budget key. */
  clearBudgetKey: boolean;
  /** Edit only: remove the stored inference key while no harness uses it. */
  clearApiKey: boolean;
}

export function emptyManagedDraft(): ManagedConnectionDraft {
  return {
    name: "",
    gatewayUrl: "",
    backend: "generic",
    route: "",
    agentId: "",
    models: [],
    harnesses: ["claude", "codex"],
    passthroughFamilies: [],
    shared: false,
    apiKey: "",
    passthroughKey: "",
    budgetKey: "",
    clearBudgetKey: false,
    clearApiKey: false,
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
    gatewayUrl: connection.gateway_url,
    backend: connection.backend,
    route,
    agentId,
    models: draftModelsFromConnection(connection.models),
    modelAllowlists: connection.model_allowlists,
    harnesses: [...connection.harnesses],
    passthroughFamilies: [...connection.passthrough_families],
    shared: connection.scope === "shared",
    apiKey: "",
    passthroughKey: "",
    budgetKey: "",
    clearBudgetKey: false,
    clearApiKey: false,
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

/** Whether an edit moves the connection to another gateway host, which needs that host's keys. */
export function gatewayHostChanged(original: ManagedConnection, draft: ManagedConnectionDraft) {
  return gatewayOrigin(original.gateway_url) !== gatewayOrigin(draft.gatewayUrl);
}

/** The masks of the keys the connection still holds; none once it moves to another host. */
export function storedKeys(
  original: ManagedConnection | undefined,
  draft: ManagedConnectionDraft,
): { apiKey: string | null; passthroughKey: string | null; budgetKey: string | null } {
  if (!original || gatewayHostChanged(original, draft)) {
    return { apiKey: null, passthroughKey: null, budgetKey: null };
  }
  return {
    apiKey: original.api_key,
    passthroughKey: original.passthrough_key,
    budgetKey: original.budget_key,
  };
}

/** The first problem that stops a draft being saved, or `null`. */
export function managedDraftProblem(
  draft: ManagedConnectionDraft,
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
  const stored = storedKeys(original, draft);
  const moved = original !== undefined && gatewayHostChanged(original, draft);
  const keys = [
    {
      needed: passthroughUsers(draft).length > 0,
      typed: draft.passthroughKey,
      held: stored.passthroughKey,
      name: "passthrough key",
    },
    {
      needed: inferenceUsers(draft).length > 0,
      typed: draft.apiKey,
      held: stored.apiKey,
      name: "inference API key",
    },
  ];
  for (const key of keys) {
    if (!key.needed || key.typed || key.held) continue;
    return moved
      ? `The gateway is on another machine: enter its ${key.name}.`
      : `Enter the ${key.name}.`;
  }
  return null;
}

function connectionFields(draft: ManagedConnectionDraft) {
  return {
    name: draft.name.trim(),
    gateway_url: draft.gatewayUrl.trim(),
    backend: draft.backend,
    route: draftRoute(draft),
    models: buildModelEntries(draft.models, draft.harnesses),
    ...(draft.modelAllowlists && { model_allowlists: draft.modelAllowlists }),
    harnesses: draft.harnesses,
  };
}

/** The create request. `shared` is sent only when set, so a non-admin never names it. */
export function buildCreateBody(draft: ManagedConnectionDraft): ManagedConnectionCreate {
  const body: ManagedConnectionCreate = connectionFields(draft);
  const passthrough = passthroughUsers(draft);
  if (inferenceUsers(draft).length > 0) body.api_key = draft.apiKey;
  if (passthrough.length > 0) {
    body.passthrough_key = draft.passthroughKey;
    body.passthrough_families = passthrough;
  }
  if (draft.budgetKey && reportingKeyApplies(draft)) body.budget_key = draft.budgetKey;
  if (draft.shared) body.shared = true;
  return body;
}

/**
 * The update body. A key is sent only when replaced, or removed while unused, and never for
 * a key the form hides, so that key stays stored.
 */
export function buildPatchBody(
  draft: ManagedConnectionDraft,
  original?: ManagedConnection,
): ManagedConnectionPatch {
  const body: ManagedConnectionPatch = connectionFields(draft);
  const passthrough = passthroughUsers(draft);
  const stored = storedKeys(original, draft);
  const inferenceUsed = inferenceUsers(draft).length > 0;
  if (draft.apiKey && (inferenceUsed || stored.apiKey)) body.api_key = draft.apiKey;
  else if (draft.clearApiKey && !inferenceUsed && stored.apiKey) body.api_key = null;
  if (draft.passthroughKey && passthrough.length > 0) body.passthrough_key = draft.passthroughKey;
  if (reportingKeyShown(draft, stored.budgetKey)) {
    if (draft.budgetKey) body.budget_key = draft.budgetKey;
    else if (draft.clearBudgetKey) body.budget_key = null;
  }
  if (!original || !sameFamilies(passthrough, original.passthrough_families)) {
    body.passthrough_families = passthrough;
  }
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
