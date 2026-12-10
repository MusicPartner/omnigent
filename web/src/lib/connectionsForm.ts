// Pure form logic for the connections UI: turning drafts into request bodies and stored
// project config into drafts. Kept out of the components so it is unit-testable.

import type {
  AccessMode,
  ConnectionBackend,
  ConnectionCapabilities,
  ConnectionFamily,
  DiscoveredModel,
  KeyKind,
  ManagedConnection,
  ManagedConnectionCreate,
  ManagedConnectionModel,
  ManagedConnectionPatch,
  PersonKey,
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
 * models were not listed (own login, or a key the viewer lacks) was added by hand and stays.
 *
 * @param listedFamilies The harnesses whose key listed models; absent means all of them.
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

export const ACCESS_MODE_LABELS: Record<AccessMode, string> = {
  connection_key: "Connection key",
  own_login: "Own login",
  personal_key: "Personal chat key",
};
export const KEY_KIND_LABELS: Record<KeyKind, string> = {
  passthrough: "Passthrough key",
  personal_chat: "Personal chat key",
};

/** A harness family's name as the server gives it, else its id. */
export function familyLabel(capabilities: ConnectionCapabilities, family: ConnectionFamily) {
  return capabilities.families.find((entry) => entry.id === family)?.label ?? family;
}

/** The access modes the server accepts for *family* on *backend*; the connection key if unknown. */
export function allowedAccessModes(
  capabilities: ConnectionCapabilities,
  backend: ConnectionBackend,
  family: ConnectionFamily,
): AccessMode[] {
  const modes = capabilities.backends[backend]?.[family];
  return modes && modes.length > 0 ? modes : ["connection_key"];
}

// What a personal chat key reaches for each harness, in the gateway's own terms.
const PERSONAL_KEY_REACH: Partial<Record<ConnectionFamily, string>> = {
  claude: "the Anthropic key or subscription mapped to it",
  codex: "the ChatGPT/Codex subscription or OpenAI key mapped to it",
  copilot: "the GitHub Copilot subscription mapped to it",
};

// Which harnesses a family covers, where its name alone does not say.
const FAMILY_SCOPE: Partial<Record<ConnectionFamily, string>> = {
  copilot: " Covers the Copilot SDK and the Copilot CLI agent.",
};

/** One line on what an access mode means for one harness, shown under its select. */
export function accessHint(mode: AccessMode, label: string, family: ConnectionFamily): string {
  const scope = FAMILY_SCOPE[family] ?? "";
  if (mode === "own_login") {
    return (
      `${label} keeps each person's own login on their host. Their passthrough key only ` +
      `identifies them to Archestra; without one their session is refused.${scope}`
    );
  }
  if (mode === "personal_key") {
    const reach = PERSONAL_KEY_REACH[family] ?? "the providers and subscriptions mapped to it";
    return (
      `${label} sends each person's personal chat key as the Inference API key, so the ` +
      `gateway uses ${reach}. Without one their session is refused.${scope}`
    );
  }
  return `${label} sends this connection's Inference API key.${scope}`;
}

/** The access mode of *family* in the draft: the connection key unless chosen otherwise. */
export function draftAccess(draft: ManagedConnectionDraft, family: ConnectionFamily): AccessMode {
  return draft.access[family] ?? "connection_key";
}

/** The draft after an access change of one family. */
export function withFamilyAccess(
  draft: ManagedConnectionDraft,
  family: ConnectionFamily,
  mode: AccessMode,
): ManagedConnectionDraft {
  return {
    ...draft,
    access: { ...draft.access, [family]: mode },
    // Choosing Claude's access leaves the stored form whose key sits on the connection.
    storedPassthroughKey: draft.storedPassthroughKey && family !== "claude",
  };
}

/** The draft after a harness is turned on or off. */
export function withHarness(
  draft: ManagedConnectionDraft,
  family: ConnectionFamily,
  on: boolean,
): ManagedConnectionDraft {
  const harnesses = on
    ? [...draft.harnesses.filter((f) => f !== family), family]
    : draft.harnesses.filter((f) => f !== family);
  return { ...draft, harnesses };
}

/** The `access` a save sends: every served family's mode, among those the server allows. */
export function draftAccessBody(
  draft: ManagedConnectionDraft,
  capabilities: ConnectionCapabilities,
): Partial<Record<ConnectionFamily, AccessMode>> {
  const access: Partial<Record<ConnectionFamily, AccessMode>> = {};
  for (const family of draft.harnesses) {
    const mode = draftAccess(draft, family);
    const allowed = allowedAccessModes(capabilities, draft.backend, family);
    access[family] = allowed.includes(mode) ? mode : "connection_key";
  }
  return access;
}

/** The automatic-model families still on the connection key; a stored result can predate an access change. */
export function autoModelFamilies(connection: ManagedConnection): ConnectionFamily[] {
  const families = connection.auto_models?.families ?? [];
  return families.filter(
    (family) => (connection.access?.[family] ?? "connection_key") === "connection_key",
  );
}

/** The served families whose sessions send the connection's own Inference API key. */
export function connectionKeyFamilies(draft: ManagedConnectionDraft): ConnectionFamily[] {
  if (draft.storedPassthroughKey) return [];
  return draft.harnesses.filter((family) => draftAccess(draft, family) === "connection_key");
}

/** Whether the connection stores a key of its own: some family uses it, or the stored form. */
export function needsConnectionKey(draft: ManagedConnectionDraft): boolean {
  return draft.storedPassthroughKey || connectionKeyFamilies(draft).length > 0;
}

/** The connection's access per family for a list row: "Claude: own login · Codex: connection key". */
export function accessSummary(
  connection: ManagedConnection,
  capabilities: ConnectionCapabilities,
): string {
  return connection.harnesses
    .map((family) => {
      const mode = connection.access?.[family] ?? "connection_key";
      return `${familyLabel(capabilities, family)}: ${ACCESS_MODE_LABELS[mode].toLowerCase()}`;
    })
    .join(" · ");
}

/** The viewer's stored key a session of *family* would send, or `null` when they have none. */
export function viewerKey(
  keys: readonly PersonKey[],
  origin: string,
  kind: KeyKind,
  family: ConnectionFamily,
): PersonKey | null {
  const here = keys.filter((key) => key.gateway_origin === origin && key.kind === kind);
  return (
    here.find((key) => key.family === family) ??
    (kind === "passthrough" ? (here.find((key) => key.family === null) ?? null) : null)
  );
}

/** How one harness family's models can be listed or tested by the viewer. */
export interface FamilyModelSource {
  family: ConnectionFamily;
  access: AccessMode;
  /** Whether the server holds a key to list or test this family's models for the viewer. */
  usable: boolean;
  /** Which key that is, or why there is none. */
  note: string;
}

/**
 * Per served family, the key behind its model list: the connection's key, the viewer's own
 * personal chat key, or none (own login, or a key the viewer has not stored).
 */
export function familyModelSources(
  draft: ManagedConnectionDraft,
  capabilities: ConnectionCapabilities,
  keys: readonly PersonKey[],
  connection?: ManagedConnection,
): FamilyModelSource[] {
  const origin = connection?.gateway_origin ?? gatewayOrigin(draft.gatewayUrl);
  return draft.harnesses.map((family) => {
    const label = familyLabel(capabilities, family);
    const access = draftAccess(draft, family);
    if (draft.storedPassthroughKey || access === "own_login") {
      return {
        family,
        access,
        usable: false,
        note:
          `${label} runs on each person's own login, which the server does not hold: its ` +
          `models cannot be listed or tested here. Add model names by hand, or leave ${label} ` +
          "without models to use its own default.",
      };
    }
    if (access === "personal_key") {
      const key = viewerKey(keys, origin, "personal_chat", family);
      return {
        family,
        access,
        usable: key !== null,
        note: key
          ? `${label} is listed and tested with your personal chat key${key.key ? ` ${key.key}` : ""}.`
          : `${label} uses each person's personal chat key and you have none for this ` +
            "gateway. Add yours under Your keys to list its models, or add model names by hand.",
      };
    }
    const stored = Boolean(connection?.api_key);
    return {
      family,
      access,
      usable: stored,
      note: stored
        ? `${label} is listed and tested with the connection's Inference API key.`
        : `${label} uses the connection's Inference API key; save it first.`,
    };
  });
}

/** One key the viewer has, or needs, for a harness at a gateway. */
export interface PersonKeyRow {
  origin: string;
  family: ConnectionFamily;
  kind: KeyKind;
  /** The key stored for this harness, or `null`. */
  stored: PersonKey | null;
  /** A gateway-wide passthrough key that serves this harness while it has none of its own. */
  inherited: PersonKey | null;
  /** Names of the connections whose access for this harness needs the key. */
  connections: string[];
}

export interface PersonKeyGroup {
  origin: string;
  rows: PersonKeyRow[];
  /** A passthrough key stored for every harness at the gateway (before per-harness keys). */
  wide: PersonKey | null;
}

/**
 * The viewer's keys by gateway: one row per harness a connection they can use runs on a
 * personal mode, then any other key they stored.
 */
export function personKeyGroups(
  connections: readonly ManagedConnection[],
  keys: readonly PersonKey[],
  capabilities: ConnectionCapabilities,
): PersonKeyGroup[] {
  const groups = new Map<string, PersonKeyGroup>();
  const group = (origin: string) => {
    const found = groups.get(origin) ?? { origin, rows: [], wide: null };
    groups.set(origin, found);
    return found;
  };
  const row = (origin: string, family: ConnectionFamily, kind: KeyKind) => {
    const rows = group(origin).rows;
    let found = rows.find((entry) => entry.family === family && entry.kind === kind);
    if (!found) {
      found = { origin, family, kind, stored: null, inherited: null, connections: [] };
      rows.push(found);
    }
    return found;
  };
  for (const connection of connections) {
    // A stored subscription connection holds its owner's key itself.
    if (!connection.gateway_origin || connection.auth_mode === "subscription_passthrough") continue;
    for (const family of connection.harnesses) {
      const kind = capabilities.key_kinds[connection.access?.[family] ?? "connection_key"];
      if (kind) row(connection.gateway_origin, family, kind).connections.push(connection.name);
    }
  }
  for (const key of keys) {
    if (key.family === null) group(key.gateway_origin).wide = key;
    else row(key.gateway_origin, key.family, key.kind).stored = key;
  }
  const order = capabilities.families.map((entry) => entry.id);
  for (const found of groups.values()) {
    for (const entry of found.rows) {
      if (entry.kind === "passthrough" && !entry.stored) entry.inherited = found.wide;
    }
    found.rows.sort(
      (a, b) => order.indexOf(a.family) - order.indexOf(b.family) || a.kind.localeCompare(b.kind),
    );
  }
  return [...groups.values()].sort((a, b) => a.origin.localeCompare(b.origin));
}

/** Whether sessions are refused for want of this key. */
export function personKeyMissing(row: PersonKeyRow): boolean {
  return row.connections.length > 0 && !row.stored && !row.inherited;
}

/** What a person is told about one key: who needs it, and what happens without it. */
export function personKeyHint(row: PersonKeyRow, label: string): string {
  const key = KEY_KIND_LABELS[row.kind].toLowerCase();
  if (row.connections.length === 0) return "No connection you can use needs this key now.";
  const how = row.kind === "passthrough" ? "on your own login" : "on your personal chat key";
  const needed = `${row.connections.join(", ")} runs ${label} ${how}.`;
  if (row.stored) return needed;
  if (row.inherited) {
    return `${needed} It uses your gateway-wide passthrough key until you add one for ${label}.`;
  }
  return `${needed} Add your ${label} ${key}: without it those sessions are refused.`;
}

/** The gateways a person can add a key for: those of the connections that take personal keys. */
export function keyGatewayChoices(
  connections: readonly ManagedConnection[],
  capabilities: ConnectionCapabilities,
): { origin: string; backend: ConnectionBackend; names: string[] }[] {
  const found = new Map<string, { origin: string; backend: ConnectionBackend; names: string[] }>();
  for (const connection of connections) {
    const modes = Object.values(capabilities.backends[connection.backend] ?? {}).flat();
    if (!connection.gateway_origin || !modes.some((mode) => capabilities.key_kinds[mode])) continue;
    const entry = found.get(connection.gateway_origin) ?? {
      origin: connection.gateway_origin,
      backend: connection.backend,
      names: [],
    };
    entry.names.push(connection.name);
    found.set(connection.gateway_origin, entry);
  }
  return [...found.values()].sort((a, b) => a.origin.localeCompare(b.origin));
}

/** The key kinds *family* can use, on *backend* or (for a typed gateway URL) on any backend. */
export function keyKindsFor(
  capabilities: ConnectionCapabilities,
  family: ConnectionFamily,
  backend?: ConnectionBackend,
): KeyKind[] {
  const backends = backend ? [backend] : Object.keys(capabilities.backends);
  const kinds = backends
    .flatMap((name) => capabilities.backends[name]?.[family] ?? [])
    .map((mode) => capabilities.key_kinds[mode])
    .filter((kind): kind is KeyKind => kind !== undefined);
  return [...new Set(kinds)].sort();
}

export const PASSTHROUGH_KEY_LABEL = "Passthrough key";
export const PASSTHROUGH_KEY_HINT =
  "Your personal Archestra passthrough key, stored on this connection. It identifies you to " +
  "Archestra and is not a Claude credential; your claude.ai login never reaches Omnigent.";

export const INFERENCE_KEY_LABEL = "Inference API key";
export const REPORTING_KEY_LABEL = "Reporting API key";

/** What the connection's own key is for: the harnesses that send it. */
export function inferenceKeyHint(users: readonly string[]): string {
  return (
    "A virtual chat key used for model discovery and inference. It is not a personal platform " +
    `key. ${users.join(", ")} sessions, Discover and Test use it.`
  );
}

/**
 * Whether the optional reporting key applies. The server reads it only on Archestra, for the
 * model details of a discovery, whichever key lists the models; LiteLLM stores it for usage
 * reporting next to the connection's key. A generic gateway has no use for it.
 */
export function reportingKeyApplies(draft: ManagedConnectionDraft): boolean {
  if (draft.storedPassthroughKey) return false;
  if (draft.backend === "archestra") {
    return draft.harnesses.some((family) => draftAccess(draft, family) !== "own_login");
  }
  return draft.backend === "litellm" && connectionKeyFamilies(draft).length > 0;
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

function sameAccess(a: ManagedConnectionDraft, b: ManagedConnectionDraft): boolean {
  return (
    a.storedPassthroughKey === b.storedPassthroughKey &&
    [...a.harnesses].sort().join() === [...b.harnesses].sort().join() &&
    a.harnesses.every((family) => draftAccess(a, family) === draftAccess(b, family))
  );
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
    // Each harness is listed with the key its saved access names.
    !sameAccess(draft, saved)
  );
}

/**
 * The draft after a backend change: Archestra prefills its model-router route, and a harness
 * whose access mode the new backend does not allow goes back to the connection key.
 */
export function withBackend(
  draft: ManagedConnectionDraft,
  backend: ConnectionBackend,
  capabilities: ConnectionCapabilities,
): ManagedConnectionDraft {
  const access = Object.fromEntries(
    Object.entries(draft.access).filter(([family, mode]) =>
      allowedAccessModes(capabilities, backend, family as ConnectionFamily).includes(mode),
    ),
  );
  if (backend === "archestra" && !draft.route.trim()) {
    return { ...draft, backend, access, route: archestraDefaultRoute(draft.gatewayUrl) };
  }
  if (backend !== "archestra" && draft.backend === "archestra") {
    const route = draft.route.trim() === ARCHESTRA_ROUTE ? "" : draft.route;
    // Only Archestra reads a passthrough key.
    return { ...draft, backend, access, route, agentId: "", storedPassthroughKey: false };
  }
  return { ...draft, backend, access };
}

export interface ManagedConnectionDraft {
  name: string;
  /** The access mode chosen per harness family; a family left out uses the connection key. */
  access: Partial<Record<ConnectionFamily, AccessMode>>;
  /**
   * The stored form from before per-person keys (`auth_mode: subscription_passthrough`): Claude
   * on own login with the owner's passthrough key held by the connection itself.
   */
  storedPassthroughKey: boolean;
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
    access: {},
    storedPassthroughKey: false,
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
    access: { ...(connection.access ?? {}) },
    storedPassthroughKey: connection.auth_mode === "subscription_passthrough",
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
  const key = draft.storedPassthroughKey ? "passthrough key" : "inference API key";
  if (!needsConnectionKey(draft) || draft.apiKey) return null;
  // A key is missing when none is stored, or the stored one belongs to another gateway host.
  if (mode === "create" || (original !== undefined && !original.api_key))
    return `Enter the ${key}.`;
  if (original && gatewayHostChanged(original, draft)) {
    return `The gateway is on another host: enter its ${key}.`;
  }
  return null;
}

/** The create request. `shared` is sent only when set, so a non-admin never names it. */
export function buildCreateBody(
  draft: ManagedConnectionDraft,
  capabilities: ConnectionCapabilities,
): ManagedConnectionCreate {
  const body: ManagedConnectionCreate = {
    name: draft.name.trim(),
    gateway_url: draft.gatewayUrl.trim(),
    backend: draft.backend,
    route: draftRoute(draft),
    models: buildModelEntries(draft.models, draft.harnesses),
    harnesses: draft.harnesses,
  };
  // No harness on the connection's key: the connection stores none.
  if (needsConnectionKey(draft)) body.api_key = draft.apiKey;
  if (draft.budgetKey && reportingKeyApplies(draft)) body.budget_key = draft.budgetKey;
  if (draft.shared) body.shared = true;
  const access = draftAccessBody(draft, capabilities);
  // Sent only when set, so a server without the field still accepts a plain create.
  if (Object.values(access).some((mode) => mode !== "connection_key")) body.access = access;
  return body;
}

/** The update body. Keys are sent only when replaced or removed; `shared` is never sent. */
export function buildPatchBody(
  draft: ManagedConnectionDraft,
  capabilities: ConnectionCapabilities,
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
  if (draft.apiKey && needsConnectionKey(draft)) body.api_key = draft.apiKey;
  if (draft.budgetKey) body.budget_key = draft.budgetKey;
  else if (draft.clearBudgetKey) body.budget_key = null;
  // The stored form keeps its auth mode and its key until Claude's access is chosen anew.
  if (draft.storedPassthroughKey) return body;
  if (original?.auth_mode === "subscription_passthrough") body.auth_mode = "virtual_key";
  const access = draftAccessBody(draft, capabilities);
  const stored = original?.auth_mode === "subscription_passthrough" ? {} : original?.access;
  // Sent only when a served harness changes mode, so a rename restarts no session.
  if (draft.harnesses.some((f) => access[f] !== (stored?.[f] ?? "connection_key"))) {
    body.access = access;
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
