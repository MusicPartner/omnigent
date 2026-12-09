import { describe, expect, it } from "vitest";

import type { ManagedConnection } from "./connectionsApi";
import {
  buildCreateBody,
  buildModels,
  buildPatchBody,
  buildProjectConnectionBody,
  draftFromConnection,
  draftFromProjectConnection,
  emptyManagedDraft,
  gatewayHostChanged,
  managedDraftProblem,
  parseModelIds,
  projectConnectionProblem,
  readProjectConnection,
} from "./connectionsForm";

const STORED: ManagedConnection = {
  id: "c1",
  name: "Team gateway",
  scope: "personal",
  gateway_url: "https://gateway.example.com",
  backend: "litellm",
  route: "/v1",
  models: [
    { id: "m-a", display_name: "Model A", default: true, wire_api: "chat" },
    { id: "m-b", context_window: 1000 },
  ],
  harnesses: ["claude"],
  api_key: "****abcd",
  budget_key: "****wxyz",
};

describe("parseModelIds", () => {
  it("splits lines and commas, trims, and drops blanks and repeats", () => {
    expect(parseModelIds(" a, b\n\nb\n c ")).toEqual(["a", "b", "c"]);
  });
});

describe("buildModels", () => {
  it("keeps the fields of a model that already exists and moves the default flag", () => {
    expect(buildModels(["m-a", "m-b", "m-c"], "m-b", STORED.models)).toEqual([
      { id: "m-a", display_name: "Model A", wire_api: "chat" },
      { id: "m-b", context_window: 1000, default: true },
      { id: "m-c" },
    ]);
  });
});

describe("managed connection bodies", () => {
  it("refuses a draft without a key on create but not on edit", () => {
    const draft = { ...emptyManagedDraft(), name: "n", gatewayUrl: "https://gateway.example.com" };
    expect(managedDraftProblem(draft, "create")).toBe("Enter the API key.");
    expect(managedDraftProblem(draft, "edit")).toBeNull();
    expect(managedDraftProblem({ ...draft, gatewayUrl: "gateway" }, "edit")).toMatch(/http/);
    expect(managedDraftProblem({ ...draft, harnesses: [] }, "edit")).toMatch(/harness/);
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
    expect(managedDraftProblem(moved, "edit", STORED)).toMatch(/API key/);
    expect(managedDraftProblem({ ...moved, apiKey: "sk-new" }, "edit", STORED)).toBeNull();
    expect(managedDraftProblem(draft, "edit", STORED)).toBeNull();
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
    expect(buildCreateBody({ ...draft, shared: true, budgetKey: "bk" })).toMatchObject({
      shared: true,
      budget_key: "bk",
    });
  });

  it("starts an edit with empty keys and so sends no key unless replaced", () => {
    const draft = draftFromConnection(STORED);
    expect(draft.apiKey).toBe("");
    expect(draft.budgetKey).toBe("");
    expect(draft.defaultModel).toBe("m-a");
    const kept = buildPatchBody(draft, STORED);
    expect(kept).not.toHaveProperty("api_key");
    expect(kept).not.toHaveProperty("budget_key");
    expect(kept.models?.[0]).toEqual({
      id: "m-a",
      display_name: "Model A",
      wire_api: "chat",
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
