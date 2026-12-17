import { describe, expect, it } from "vitest";

import type {
  AutoModelsStatus,
  ConnectionFamily,
  DiscoveredModel,
  ManagedConnection,
} from "./connectionsApi";
import {
  ARCHESTRA_ROUTE,
  addDraftModel,
  archestraDefaultRoute,
  autoModelWarning,
  buildCreateBody,
  buildModelEntries,
  buildPatchBody,
  buildProjectConnectionBody,
  draftFromConnection,
  draftFromProjectConnection,
  draftInferenceUrl,
  draftModelsFromConnection,
  draftRoute,
  emptyManagedDraft,
  gatewayDraftUnsaved,
  gatewayHostChanged,
  inferModelFamilies,
  inferenceUsers,
  keySummary,
  managedDraftProblem,
  modelCountLabel,
  mergeDiscovery,
  parseModelIds,
  passthroughOffered,
  passthroughOnly,
  passthroughUsers,
  projectConnectionProblem,
  readProjectConnection,
  reportingKeyApplies,
  reportingKeyHint,
  setDefaultModel,
  splitArchestraRoute,
  toggleModelHarness,
  withBackend,
  withHarnesses,
  withPassthroughFamilies,
  withShared,
} from "./connectionsForm";

const STORED: ManagedConnection = {
  id: "c1",
  name: "Team gateway",
  scope: "personal",
  gateway_url: "https://gateway.example.com",
  backend: "litellm",
  route: "/v1",
  models: [
    { id: "m-a", display_name: "Model A", default: true, wire_api: "chat", vision: false },
    { id: "m-b", context_window: 1000 },
  ],
  harnesses: ["claude"],
  passthrough_families: [],
  api_key: "****abcd",
  passthrough_key: null,
  budget_key: "****wxyz",
};

describe("parseModelIds", () => {
  it("splits lines and commas, trims, and drops blanks and repeats", () => {
    expect(parseModelIds(" a, b\n\nb\n c ")).toEqual(["a", "b", "c"]);
  });
});

function discovered(id: string, harnesses: DiscoveredModel["harnesses"]): DiscoveredModel {
  return {
    id,
    display_name: null,
    provider: null,
    backing_model: null,
    vendor_family: "other",
    wire_api: "responses",
    tools: null,
    vision: null,
    reasoning: null,
    context_window: null,
    unusable: null,
    harnesses,
  };
}

describe("managed connection models", () => {
  it("classifies an untagged model id like the server", () => {
    expect(inferModelFamilies("openai:gpt-6-luna")).toEqual(["codex", "copilot"]);
    expect(inferModelFamilies("github-copilot:claude-haiku-5")).toEqual(["claude", "copilot"]);
    expect(inferModelFamilies("team/coder")).toEqual(["claude", "codex", "copilot"]);
  });

  it("reads stored entries as one row per model, with defaults per harness", () => {
    const rows = draftModelsFromConnection([
      { id: "claude-haiku-5", harnesses: ["claude"], default: true },
      { id: "claude-haiku-5", harnesses: ["copilot"] },
      { id: "gpt-6-luna", harnesses: ["codex"], default: true, auto: true },
    ]);
    expect(rows.map((r) => [r.id, r.harnesses, r.defaults, r.auto])).toEqual([
      ["claude-haiku-5", ["claude", "copilot"], ["claude"], false],
      ["gpt-6-luna", ["codex"], ["codex"], true],
    ]);
  });

  it("keeps automatic harnesses out of a row that has configured ones", () => {
    const stored = [
      { id: "shared-model", harnesses: ["codex"] as const, default: true, auto: true },
      { id: "shared-model", harnesses: ["claude"] as const, default: true },
      { id: "shared-model", harnesses: ["copilot"] as const, auto: true },
    ];
    const rows = draftModelsFromConnection(
      stored.map((m) => ({ ...m, harnesses: [...m.harnesses] })),
    );
    expect(rows.map((r) => [r.id, r.harnesses, r.defaults, r.auto])).toEqual([
      ["shared-model", ["claude"], ["claude"], false],
    ]);
    expect(buildModelEntries(rows, ["claude", "codex", "copilot"])).toEqual([
      { id: "shared-model", harnesses: ["claude"], default: true },
    ]);
  });

  it("saves a partial default as two entries and never sends automatic picks", () => {
    const rows = draftModelsFromConnection([
      { id: "claude-haiku-5", harnesses: ["claude", "copilot"] },
      { id: "gpt-6-luna", harnesses: ["codex"], default: true, auto: true },
    ]);
    const withDefault = setDefaultModel(rows, "claude-haiku-5", "claude");
    expect(buildModelEntries(withDefault, ["claude", "codex", "copilot"])).toEqual([
      { id: "claude-haiku-5", harnesses: ["claude"], default: true },
      { id: "claude-haiku-5", harnesses: ["copilot"] },
    ]);
    // Only the connection's harnesses are sent.
    expect(buildModelEntries(withDefault, ["claude"])).toEqual([
      { id: "claude-haiku-5", harnesses: ["claude"], default: true },
    ]);
  });

  it("makes an automatic pick a chosen model once it is edited", () => {
    const rows = draftModelsFromConnection([
      { id: "gpt-6-luna", harnesses: ["codex"], default: true, auto: true },
    ]);
    const kept = toggleModelHarness(rows, "gpt-6-luna", "copilot", true);
    expect(buildModelEntries(kept, ["codex", "copilot"])).toEqual([
      { id: "gpt-6-luna", harnesses: ["codex"], default: true },
      { id: "gpt-6-luna", harnesses: ["copilot"] },
    ]);
    const off = toggleModelHarness(kept, "gpt-6-luna", "codex", false);
    expect(off[0].defaults).toEqual([]);
  });

  it("moves a harness default from one model to another", () => {
    const rows = setDefaultModel(
      setDefaultModel(
        addDraftModel(addDraftModel([], "gpt-a", ["codex"]), "gpt-b", ["codex"]),
        "gpt-a",
        "codex",
      ),
      "gpt-b",
      "codex",
    );
    expect(rows.map((r) => [r.id, r.defaults])).toEqual([
      ["gpt-a", []],
      ["gpt-b", ["codex"]],
    ]);
  });

  it("keeps the selection across a discovery and drops what the gateway no longer lists", () => {
    const rows = draftModelsFromConnection([
      { id: "gpt-6-luna", harnesses: ["codex"], default: true, vision: false },
      { id: "gpt-5-retired", harnesses: ["codex"] },
    ]);
    const merged = mergeDiscovery(rows, [
      { ...discovered("gpt-6-luna", ["codex"]), vision: true },
      discovered("gpt-6-astra", ["codex"]),
    ]);
    expect(merged.removed).toEqual(["gpt-5-retired"]);
    expect(merged.rows.map((r) => [r.id, r.harnesses])).toEqual([
      ["gpt-6-luna", ["codex"]],
      ["gpt-6-astra", []],
    ]);
    // An empty listing is suspicious: nothing is dropped.
    expect(mergeDiscovery(rows, []).rows).toHaveLength(2);
    expect(mergeDiscovery(rows, []).removed).toEqual([]);
    expect(merged.rows[0].details.vision).toBe(true);
  });

  it.each([true, false, null])("saves the discovered vision capability %s", (vision) => {
    const { rows } = mergeDiscovery([], [{ ...discovered("gpt-6-luna", ["copilot"]), vision }]);
    const chosen = toggleModelHarness(rows, "gpt-6-luna", "copilot", true);
    expect(buildModelEntries(chosen, ["copilot"])).toStrictEqual([
      {
        id: "gpt-6-luna",
        wire_api: "responses",
        harnesses: ["copilot"],
        ...(vision === null ? {} : { vision }),
      },
    ]);
  });
});

describe("managed connection bodies", () => {
  it("refuses a draft without a key on create but not on edit", () => {
    const draft = { ...emptyManagedDraft(), name: "n", gatewayUrl: "https://gateway.example.com" };
    expect(managedDraftProblem(draft)).toBe("Enter the inference API key.");
    expect(managedDraftProblem(draft, STORED)).toBeNull();
    expect(managedDraftProblem({ ...draft, gatewayUrl: "gateway" }, STORED)).toMatch(/http/);
    expect(managedDraftProblem({ ...draft, harnesses: [] }, STORED)).toMatch(/harness/);
  });

  it("asks for the key again when the gateway moves to another host", () => {
    const draft = draftFromConnection(STORED);
    const moved = { ...draft, gatewayUrl: "https://other.example.com" };
    expect(
      gatewayHostChanged(STORED, { ...draft, gatewayUrl: "https://GATEWAY.example.com:443/v2" }),
    ).toBe(false);
    expect(gatewayHostChanged(STORED, { ...draft, gatewayUrl: "http://gateway.example.com" })).toBe(
      true,
    );
    expect(managedDraftProblem(moved, STORED)).toMatch(/API key/);
    expect(managedDraftProblem({ ...moved, apiKey: "sk-new" }, STORED)).toBeNull();
    expect(managedDraftProblem(draft, STORED)).toBeNull();
  });

  it("sends shared only when set, and the budget key only when typed", () => {
    const draft = {
      ...emptyManagedDraft(),
      name: " n ",
      gatewayUrl: "https://gateway.example.com ",
      apiKey: "sk-secret",
    };
    const plain = buildCreateBody(draft);
    expect(plain).not.toHaveProperty("shared");
    expect(plain).not.toHaveProperty("budget_key");
    expect(plain.name).toBe("n");
    expect(plain.gateway_url).toBe("https://gateway.example.com");
    expect(
      buildCreateBody({ ...draft, backend: "litellm", shared: true, budgetKey: "bk" }),
    ).toMatchObject({
      shared: true,
      budget_key: "bk",
    });
  });

  it("starts an edit with empty keys and so sends no key unless replaced", () => {
    const draft = draftFromConnection(STORED);
    expect(draft.apiKey).toBe("");
    expect(draft.budgetKey).toBe("");
    expect(draft.models[0].defaults).toEqual(["claude", "codex", "copilot"]);
    const kept = buildPatchBody(draft, STORED);
    expect(kept).not.toHaveProperty("api_key");
    expect(kept).not.toHaveProperty("budget_key");
    expect(kept.models?.[0]).toEqual({
      id: "m-a",
      display_name: "Model A",
      wire_api: "chat",
      vision: false,
      harnesses: ["claude"],
      default: true,
    });
    expect(JSON.stringify(kept)).not.toContain("****");
  });

  it("sends a replaced key, and null to remove the budget key", () => {
    const draft = draftFromConnection(STORED);
    expect(buildPatchBody({ ...draft, apiKey: "sk-new" }, STORED).api_key).toBe("sk-new");
    expect(buildPatchBody({ ...draft, clearBudgetKey: true }, STORED).budget_key).toBeNull();
    expect(
      buildPatchBody({ ...draft, clearBudgetKey: true, budgetKey: "bk2" }, STORED).budget_key,
    ).toBe("bk2");
  });
});

describe("passthrough harnesses", () => {
  const personal = {
    ...emptyManagedDraft(),
    name: "n",
    gatewayUrl: "https://gateway.example.com",
    backend: "archestra" as const,
    route: ARCHESTRA_ROUTE,
    harnesses: ["claude", "codex", "copilot"] as const,
  };
  const draft = { ...personal, harnesses: [...personal.harnesses] };

  it("offers passthrough only on a personal Archestra connection", () => {
    expect(passthroughOffered(draft)).toBe(true);
    expect(passthroughOffered({ ...draft, shared: true })).toBe(false);
    expect(passthroughOffered({ ...draft, backend: "litellm" })).toBe(false);
    expect(passthroughOffered({ ...draft, harnesses: [] })).toBe(false);
  });

  it("splits the harnesses by the key they send", () => {
    const split = withPassthroughFamilies(draft, ["codex", "claude"]);
    expect(split.passthroughFamilies).toEqual(["claude", "codex"]);
    expect(passthroughUsers(split)).toEqual(["claude", "codex"]);
    expect(inferenceUsers(split)).toEqual(["copilot"]);
    // Only a served harness can be on passthrough.
    expect(
      withPassthroughFamilies({ ...draft, harnesses: ["claude"] }, ["codex"]).passthroughFamilies,
    ).toEqual([]);
  });

  it("removes an unselected harness from passthrough", () => {
    const split = withPassthroughFamilies(draft, ["claude", "codex"]);
    expect(withHarnesses(split, ["codex", "copilot"]).passthroughFamilies).toEqual(["codex"]);
  });

  it("clears passthrough when the backend leaves Archestra or the connection is shared", () => {
    const split = withPassthroughFamilies(draft, ["claude"]);
    expect(withBackend(split, "litellm").passthroughFamilies).toEqual([]);
    expect(withShared(split, true).passthroughFamilies).toEqual([]);
    expect(withBackend(split, "archestra").passthroughFamilies).toEqual(["claude"]);
  });

  it("requires each key its harnesses send, unless one is stored", () => {
    const split = withPassthroughFamilies(draft, ["claude", "codex"]);
    expect(managedDraftProblem(split)).toBe("Enter the passthrough key.");
    const withPass = { ...split, passthroughKey: "pk" };
    expect(managedDraftProblem(withPass)).toBe("Enter the inference API key.");
    expect(managedDraftProblem({ ...withPass, apiKey: "sk" })).toBeNull();
    // Every harness on passthrough: no inference key is asked for.
    const all = withPassthroughFamilies(withPass, ["claude", "codex", "copilot"]);
    expect(managedDraftProblem(all)).toBeNull();
    expect(inferenceUsers(all)).toEqual([]);
  });

  it("asks for stored keys again only when the gateway host changes", () => {
    const stored: ManagedConnection = {
      ...STORED,
      backend: "archestra",
      harnesses: ["claude", "copilot"],
      passthrough_families: ["claude"],
      passthrough_key: "****1111",
    };
    const open = draftFromConnection(stored);
    expect(managedDraftProblem(open, stored)).toBeNull();
    const moved = { ...open, gatewayUrl: "https://other.example.com" };
    expect(managedDraftProblem(moved, stored)).toBe(
      "The gateway is on another machine: enter its passthrough key.",
    );
  });

  it("sends the passthrough families and keys, and a change only when it differs", () => {
    const split = {
      ...withPassthroughFamilies(draft, ["claude", "codex"]),
      passthroughKey: "pk",
      apiKey: "sk",
      budgetKey: "bk",
    };
    expect(buildCreateBody(split)).toMatchObject({
      harnesses: ["claude", "codex", "copilot"],
      passthrough_families: ["claude", "codex"],
      passthrough_key: "pk",
      api_key: "sk",
      budget_key: "bk",
    });
    const stored: ManagedConnection = {
      ...STORED,
      backend: "archestra",
      harnesses: ["claude", "codex", "copilot"],
      passthrough_families: ["claude", "codex"],
      passthrough_key: "****1111",
    };
    const unchanged = buildPatchBody(draftFromConnection(stored), stored);
    expect(unchanged).not.toHaveProperty("passthrough_families");
    expect(unchanged).not.toHaveProperty("passthrough_key");
    expect(unchanged).not.toHaveProperty("api_key");
    const fewer = withPassthroughFamilies(draftFromConnection(stored), ["claude"]);
    expect(buildPatchBody(fewer, stored).passthrough_families).toEqual(["claude"]);
  });

  it("sends no key a hidden row holds", () => {
    const stored: ManagedConnection = {
      ...STORED,
      backend: "archestra",
      harnesses: ["claude", "copilot"],
      passthrough_families: [],
      api_key: null,
      budget_key: null,
    };
    const all = {
      ...withPassthroughFamilies(draftFromConnection(stored), ["claude", "copilot"]),
      apiKey: "typed-before",
      passthroughKey: "pk",
      clearApiKey: true,
      clearBudgetKey: true,
    };
    const body = buildPatchBody(all, stored);
    expect(body).not.toHaveProperty("api_key");
    expect(body).not.toHaveProperty("budget_key");
    expect(body).toMatchObject({
      passthrough_key: "pk",
      passthrough_families: ["claude", "copilot"],
    });
  });

  it("removes or replaces a stored key no harness uses, and keeps one a harness uses", () => {
    const stored: ManagedConnection = {
      ...STORED,
      backend: "archestra",
      passthrough_families: ["claude"],
      passthrough_key: "****1111",
    };
    const unused = draftFromConnection(stored);
    expect(buildPatchBody(unused, stored)).not.toHaveProperty("api_key");
    const removed = buildPatchBody({ ...unused, clearApiKey: true, clearBudgetKey: true }, stored);
    expect(removed).toMatchObject({ api_key: null, budget_key: null });
    expect(buildPatchBody({ ...unused, apiKey: "sk-new" }, stored).api_key).toBe("sk-new");
    const used = withPassthroughFamilies(unused, []);
    expect(buildPatchBody({ ...used, clearApiKey: true }, stored)).not.toHaveProperty("api_key");
  });

  it("shows the reporting key only beside an inference key on Archestra or LiteLLM", () => {
    const split = withPassthroughFamilies(draft, ["claude", "codex"]);
    expect(reportingKeyApplies(split)).toBe(true);
    expect(
      reportingKeyApplies(withPassthroughFamilies(draft, ["claude", "codex", "copilot"])),
    ).toBe(false);
    expect(reportingKeyApplies({ ...draft, backend: "litellm" })).toBe(true);
    expect(reportingKeyApplies({ ...draft, backend: "generic" })).toBe(false);
  });

  it("summarises a connection's keys on one line", () => {
    const stored: ManagedConnection = {
      ...STORED,
      harnesses: ["claude", "codex", "copilot"],
      passthrough_families: ["claude", "codex"],
    };
    expect(keySummary(stored)).toBe("Claude, Codex: your own sign-in · Copilot: Inference API key");
    expect(keySummary({ ...stored, passthrough_families: [] })).toBe(
      "Claude, Codex, Copilot: Inference API key",
    );
    expect(modelCountLabel([])).toBe("no models");
    expect(modelCountLabel([{ id: "a" }])).toBe("1 model added");
    expect(modelCountLabel([{ id: "a" }, { id: "a" }, { id: "b" }])).toBe("2 models added");
  });

  it("knows a connection whose every harness keeps its own sign-in", () => {
    const both: ManagedConnection = {
      ...STORED,
      harnesses: ["claude", "codex"],
      passthrough_families: ["claude", "codex"],
    };
    expect(passthroughOnly(both)).toBe(true);
    expect(passthroughOnly({ ...both, passthrough_families: ["claude"] })).toBe(false);
    expect(passthroughOnly({ ...both, harnesses: [], passthrough_families: [] })).toBe(false);
  });
});

describe("automatic model warning", () => {
  const withAuto = (
    families: ConnectionFamily[],
    status: AutoModelsStatus["status"] = "failed",
    passthroughFamilies: ConnectionFamily[] = [],
  ): ManagedConnection => ({
    ...STORED,
    harnesses: ["claude", "codex", "copilot"],
    passthrough_families: passthroughFamilies,
    auto_models: { status, message: "stored text", families, checked_at: 1 },
  });

  it("names one harness by display name and points at the models table in the form", () => {
    expect(autoModelWarning(withAuto(["claude"]), "form")).toBe(
      "Claude has no automatic model on this connection: the gateway lists no suitable model or " +
        "could not be reached. Claude uses its own default; add a model below to choose one.",
    );
  });

  it("tells the list to edit the connection, since nothing is below it", () => {
    expect(autoModelWarning(withAuto(["claude"]), "list")).toBe(
      "Claude has no automatic model on this connection: the gateway lists no suitable model or " +
        "could not be reached. Claude uses its own default. Edit the connection and add a model to choose one.",
    );
  });

  it("joins two harnesses with and and uses the plural", () => {
    expect(autoModelWarning(withAuto(["claude", "codex"]), "form")).toBe(
      "Claude and Codex have no automatic model on this connection: the gateway lists no suitable " +
        "model or could not be reached. They use their own defaults; add a model below to choose one.",
    );
  });

  it("joins three harnesses with commas and a final and", () => {
    expect(autoModelWarning(withAuto(["claude", "codex", "copilot"]), "list")).toMatch(
      /^Claude, Codex and Copilot have no automatic model .* They use their own defaults\. Edit the connection/,
    );
  });

  it("leaves out a harness on passthrough, which keeps its own default", () => {
    expect(autoModelWarning(withAuto(["claude", "codex"], "failed", ["claude"]), "form")).toMatch(
      /^Codex has no automatic model/,
    );
    expect(autoModelWarning(withAuto(["claude"], "failed", ["claude"]), "form")).toBeNull();
  });

  it("is absent when the automatic pick succeeded or no harness needs one", () => {
    expect(autoModelWarning(withAuto(["claude"], "ok"), "form")).toBeNull();
    expect(autoModelWarning(withAuto([]), "form")).toBeNull();
    expect(autoModelWarning(STORED, "form")).toBeNull();
  });
});

describe("Archestra routing", () => {
  const ARCHESTRA: ManagedConnection = { ...STORED, backend: "archestra", route: "" };

  it("defaults to the model router unless the gateway URL names a /v1 path", () => {
    expect(archestraDefaultRoute("https://gateway.example.com")).toBe(ARCHESTRA_ROUTE);
    expect(archestraDefaultRoute("https://gateway.example.com/v1/model-router")).toBe("");
    expect(archestraDefaultRoute("not a url")).toBe(ARCHESTRA_ROUTE);
  });

  it("splits an agent route and builds it back, encoding the agent ID", () => {
    expect(splitArchestraRoute("/v1/model-router/agent%201")).toEqual({
      route: ARCHESTRA_ROUTE,
      agentId: "agent 1",
    });
    expect(splitArchestraRoute("/v1/openai")).toEqual({ route: "/v1/openai", agentId: "" });
    expect(splitArchestraRoute("/v1/model-router/a/b")).toEqual({
      route: "/v1/model-router/a/b",
      agentId: "",
    });
    const draft = { ...emptyManagedDraft(), backend: "archestra" as const, route: ARCHESTRA_ROUTE };
    expect(draftRoute({ ...draft, agentId: " agent 1 " })).toBe("/v1/model-router/agent%201");
    expect(draftRoute(draft)).toBe(ARCHESTRA_ROUTE);
    // Another backend never sends an agent ID.
    expect(draftRoute({ ...draft, backend: "generic", agentId: "agent-1" })).toBe(ARCHESTRA_ROUTE);
  });

  it("prefills the model router for Archestra and drops it when leaving", () => {
    const blank = { ...emptyManagedDraft(), gatewayUrl: "https://gateway.example.com" };
    const archestra = withBackend(blank, "archestra");
    expect(archestra.route).toBe(ARCHESTRA_ROUTE);
    expect(withBackend({ ...archestra, agentId: "a1" }, "litellm")).toMatchObject({
      backend: "litellm",
      route: "",
      agentId: "",
    });
    // A route the user typed is kept.
    expect(withBackend({ ...blank, route: "/v1" }, "archestra").route).toBe("/v1");
  });

  it("opens a stored Archestra connection with its route and agent ID", () => {
    expect(draftFromConnection(ARCHESTRA)).toMatchObject({ route: ARCHESTRA_ROUTE, agentId: "" });
    const agent = { ...ARCHESTRA, route: "/v1/model-router/agent-7" };
    expect(draftFromConnection(agent)).toMatchObject({
      route: ARCHESTRA_ROUTE,
      agentId: "agent-7",
    });
    expect(buildPatchBody(draftFromConnection(agent), agent).route).toBe(
      "/v1/model-router/agent-7",
    );
    expect(gatewayDraftUnsaved(ARCHESTRA, draftFromConnection(ARCHESTRA))).toBe(false);
    expect(gatewayDraftUnsaved(agent, { ...draftFromConnection(agent), agentId: "other" })).toBe(
      true,
    );
  });

  it("shows the URL sessions call and refuses an agent ID off the model router", () => {
    const draft = draftFromConnection({ ...ARCHESTRA, route: "/v1/model-router/agent-7" });
    expect(draftInferenceUrl(draft)).toBe("https://gateway.example.com/v1/model-router/agent-7");
    expect(draftInferenceUrl({ ...draft, route: "", agentId: "" })).toBe(
      "https://gateway.example.com/v1/model-router",
    );
    expect(managedDraftProblem({ ...draft, route: "/v1/openai" }, ARCHESTRA)).toBe(
      "An agent ID needs the /v1/model-router route.",
    );
  });

  it("names the reporting key's role per backend, never as an inference key", () => {
    expect(reportingKeyHint("archestra")).toMatch(/Archestra personal platform API key/);
    expect(reportingKeyHint("litellm")).toMatch(/LiteLLM user-owned Management key/);
    for (const backend of ["generic", "litellm", "archestra"] as const) {
      expect(reportingKeyHint(backend)).toMatch(/never replaces the inference API key/);
    }
  });
});

describe("project connections", () => {
  const config = {
    connections: {
      codex: {
        source: "harness-native",
        codex_profile: "team-a",
        enforce: false,
        isolate_config: true,
        models: ["m1", "m2"],
      },
      claude: { source: "managed", connection_id: "c1", enforce: true },
    },
  };

  it("reads a stored binding per family and returns null without one", () => {
    expect(readProjectConnection(config, "codex")).toEqual({
      source: "harness-native",
      codexProfile: "team-a",
      claudeSettings: null,
      enforce: false,
      isolateConfig: true,
      models: ["m1", "m2"],
      connectionId: null,
    });
    expect(readProjectConnection(config, "claude")?.connectionId).toBe("c1");
    expect(readProjectConnection({}, "codex")).toBeNull();
    expect(readProjectConnection({ connections: "bad" }, "codex")).toBeNull();
    expect(readProjectConnection(undefined, "codex")).toBeNull();
  });

  it("seeds a draft from the binding, default model first", () => {
    const draft = draftFromProjectConnection(readProjectConnection(config, "codex"), "codex");
    expect(draft).toMatchObject({
      choice: "native",
      reference: "team-a",
      enforce: false,
      defaultModel: "m1",
      modelsText: "m1\nm2",
    });
    expect(draftFromProjectConnection(null, "claude").choice).toBe("none");
  });

  it("needs a reference or a connection before it can be saved", () => {
    const none = draftFromProjectConnection(null, "codex");
    expect(projectConnectionProblem({ ...none, choice: "native" })).not.toBeNull();
    expect(projectConnectionProblem({ ...none, choice: "native", reference: "p" })).toBeNull();
    expect(projectConnectionProblem({ ...none, choice: "managed" })).not.toBeNull();
    expect(projectConnectionProblem({ ...none, choice: "managed", connectionId: "c1" })).toBeNull();
  });

  it("builds a native body with the default model first and the family's own field", () => {
    const base = draftFromProjectConnection(null, "codex");
    expect(
      buildProjectConnectionBody(
        {
          ...base,
          choice: "native",
          reference: " team-a ",
          modelsText: "m1\nm2",
          defaultModel: "m2",
        },
        "codex",
      ),
    ).toEqual({
      source: "harness-native",
      enforce: true,
      isolate_config: true,
      codex_profile: "team-a",
      models: ["m2", "m1"],
    });
    expect(
      buildProjectConnectionBody({ ...base, choice: "native", reference: "/s.json" }, "claude"),
    ).toEqual({
      source: "harness-native",
      enforce: true,
      isolate_config: true,
      claude_settings: "/s.json",
    });
  });

  it("builds a managed body with only the id and enforce", () => {
    const base = draftFromProjectConnection(null, "claude");
    expect(
      buildProjectConnectionBody(
        { ...base, choice: "managed", connectionId: "c1", enforce: false, modelsText: "x" },
        "claude",
      ),
    ).toEqual({ source: "managed", connection_id: "c1", enforce: false });
  });
});
