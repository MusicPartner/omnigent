import { describe, expect, it } from "vitest";
import { SERVER_CAPABILITIES as CAPS } from "./connectionCapabilitiesFixture";
import {
  FALLBACK_CAPABILITIES,
  type ConnectionCapabilities,
  type DiscoveredModel,
  type ManagedConnection,
  type PersonKey,
} from "./connectionsApi";
import {
  accessHint,
  autoModelFamilies,
  accessSummary,
  allowedAccessModes,
  buildCreateBody,
  buildPatchBody,
  connectionKeyFamilies,
  draftAccessBody,
  draftFromConnection,
  emptyManagedDraft,
  type ManagedConnectionDraft,
  familyModelSources,
  gatewayDraftUnsaved,
  keyGatewayChoices,
  keyKindsFor,
  managedDraftProblem,
  mergeDiscovery,
  needsConnectionKey,
  personKeyGroups,
  personKeyHint,
  personKeyMissing,
  reportingKeyApplies,
  viewerKey,
  withBackend,
  withFamilyAccess,
  withHarness,
} from "./connectionsForm";

const ORIGIN = "https://gateway.example.com";
const archestra: ManagedConnectionDraft = {
  ...emptyManagedDraft(),
  name: "Team",
  gatewayUrl: ORIGIN,
  backend: "archestra",
  harnesses: ["claude", "codex", "copilot"],
};

const stored = {
  id: "c1",
  name: "Team",
  scope: "shared",
  gateway_url: ORIGIN,
  gateway_origin: ORIGIN,
  backend: "archestra",
  route: "",
  models: [],
  harnesses: ["claude", "codex", "copilot"],
  api_key: "****cdef",
  budget_key: null,
  auth_mode: "virtual_key",
  access: { claude: "own_login", codex: "connection_key", copilot: "personal_key" },
} satisfies ManagedConnection;

function key(kind: PersonKey["kind"], family: PersonKey["family"], mask = "****abcd"): PersonKey {
  return { id: `${kind}-${family}`, gateway_origin: ORIGIN, kind, family, key: mask };
}

describe("the access matrix", () => {
  it("offers only the modes the server allows for a backend and harness", () => {
    expect(allowedAccessModes(CAPS, "archestra", "claude")).toEqual([
      "connection_key",
      "own_login",
      "personal_key",
    ]);
    expect(allowedAccessModes(CAPS, "archestra", "copilot")).toEqual([
      "connection_key",
      "personal_key",
    ]);
    expect(allowedAccessModes(CAPS, "generic", "codex")).toEqual(["connection_key"]);
    // A server from before the matrix: every harness on the connection key.
    expect(allowedAccessModes(FALLBACK_CAPABILITIES, "archestra", "claude")).toEqual([
      "connection_key",
    ]);
  });

  it("explains each mode for the harness it is chosen for", () => {
    expect(accessHint("connection_key", "Codex", "codex")).toBe(
      "Codex sends this connection's Inference API key.",
    );
    expect(accessHint("own_login", "Claude", "claude")).toMatch(/own login.*passthrough key/);
    expect(accessHint("personal_key", "Copilot", "copilot")).toMatch(
      /personal chat key as the Inference API key.*GitHub Copilot subscription.*Copilot SDK/,
    );
    expect(accessHint("personal_key", "Codex", "codex")).toMatch(/ChatGPT\/Codex subscription/);
  });

  it("drops a mode the new backend does not allow", () => {
    const draft = withFamilyAccess(
      withFamilyAccess(archestra, "claude", "own_login"),
      "copilot",
      "personal_key",
    );
    const litellm = withBackend(draft, "litellm", CAPS);
    expect(litellm.access).toEqual({ copilot: "personal_key" });
    expect(withBackend(draft, "generic", CAPS).access).toEqual({});
  });

  it("summarises a connection's access per harness", () => {
    expect(accessSummary(stored, CAPS)).toBe(
      "Claude: own login · Codex: connection key · Copilot: personal chat key",
    );
    expect(accessSummary({ ...stored, access: undefined, harnesses: ["codex"] }, CAPS)).toBe(
      "Codex: connection key",
    );
  });
});

describe("the connection's own key", () => {
  const personal = (["claude", "codex", "copilot"] as const).reduce(
    (draft, family) => withFamilyAccess(draft, family, "personal_key"),
    archestra,
  );

  it("is needed only while a harness uses the connection key", () => {
    expect(needsConnectionKey(archestra)).toBe(true);
    expect(managedDraftProblem(archestra, "create")).toBe("Enter the inference API key.");
    expect(needsConnectionKey(personal)).toBe(false);
    expect(managedDraftProblem(personal, "create")).toBeNull();
    const body = buildCreateBody({ ...personal, apiKey: "sk-left-over" }, CAPS);
    expect(body).not.toHaveProperty("api_key");
    expect(body.access).toEqual({
      claude: "personal_key",
      codex: "personal_key",
      copilot: "personal_key",
    });
    // Turning one harness back to the connection key asks for the key again.
    const mixed = withFamilyAccess(personal, "codex", "connection_key");
    expect(connectionKeyFamilies(mixed)).toEqual(["codex"]);
    expect(managedDraftProblem(mixed, "create")).toBe("Enter the inference API key.");
    // A stored connection without a key needs one once a harness uses it.
    const keyless = { ...stored, api_key: null };
    expect(managedDraftProblem(mixed, "edit", keyless)).toBe("Enter the inference API key.");
    expect(managedDraftProblem(mixed, "edit", stored)).toBeNull();
    // A harness that is not served asks for nothing.
    expect(needsConnectionKey(withHarness(mixed, "codex", false))).toBe(false);
  });

  it("sends a plain create without access, and access only when a mode changes", () => {
    expect(buildCreateBody({ ...archestra, apiKey: "vk" }, CAPS)).not.toHaveProperty("access");
    const draft = draftFromConnection(stored);
    expect(buildPatchBody(draft, CAPS, stored)).not.toHaveProperty("access");
    const changed = buildPatchBody(withFamilyAccess(draft, "codex", "own_login"), CAPS, stored);
    expect(changed.access).toEqual({
      claude: "own_login",
      codex: "own_login",
      copilot: "personal_key",
    });
    expect(changed).not.toHaveProperty("auth_mode");
    // Only served harnesses are named, each with a mode the server allows.
    expect(draftAccessBody(withHarness(draft, "copilot", false), CAPS)).toEqual({
      claude: "own_login",
      codex: "connection_key",
    });
    expect(gatewayDraftUnsaved(stored, draft)).toBe(false);
    expect(gatewayDraftUnsaved(stored, withFamilyAccess(draft, "codex", "own_login"))).toBe(true);
  });

  it("keeps a stored subscription connection until Claude's access is chosen anew", () => {
    const legacy: ManagedConnection = {
      ...stored,
      scope: "personal",
      harnesses: ["claude"],
      auth_mode: "subscription_passthrough",
      api_key_kind: "passthrough",
      access: { claude: "own_login" },
    };
    const draft = draftFromConnection(legacy);
    expect(draft.storedPassthroughKey).toBe(true);
    expect(needsConnectionKey(draft)).toBe(true);
    expect(connectionKeyFamilies(draft)).toEqual([]);
    const kept = buildPatchBody(draft, CAPS, legacy);
    expect(kept).not.toHaveProperty("auth_mode");
    expect(kept).not.toHaveProperty("access");
    const moved = withFamilyAccess(draft, "claude", "personal_key");
    expect(moved.storedPassthroughKey).toBe(false);
    expect(buildPatchBody(moved, CAPS, legacy)).toMatchObject({
      auth_mode: "virtual_key",
      access: { claude: "personal_key" },
    });
    // Per-person own login is a change too: the key moves off the connection.
    const perPerson = withFamilyAccess(draft, "claude", "own_login");
    expect(buildPatchBody(perPerson, CAPS, legacy).access).toEqual({ claude: "own_login" });
    expect(reportingKeyApplies(draft)).toBe(false);
  });
});

describe("the reporting key", () => {
  it("applies only where the server uses it", () => {
    const own = withFamilyAccess(
      withFamilyAccess(archestra, "claude", "own_login"),
      "codex",
      "own_login",
    );
    // Archestra reads it for the model details of a discovery, whichever key lists the models.
    expect(reportingKeyApplies(archestra)).toBe(true);
    expect(reportingKeyApplies(withFamilyAccess(own, "copilot", "personal_key"))).toBe(true);
    // Nothing is discovered for harnesses on own login.
    expect(reportingKeyApplies(withHarness(own, "copilot", false))).toBe(false);
    const litellm: ManagedConnectionDraft = { ...archestra, backend: "litellm" };
    expect(reportingKeyApplies(litellm)).toBe(true);
    const personal = (["claude", "codex", "copilot"] as const).reduce(
      (draft, family) => withFamilyAccess(draft, family, "personal_key"),
      litellm,
    );
    expect(reportingKeyApplies(personal)).toBe(false);
    expect(reportingKeyApplies({ ...archestra, backend: "generic" })).toBe(false);
    // A key typed while the area was open is not sent once it no longer applies.
    expect(buildCreateBody({ ...personal, budgetKey: "bk" }, CAPS)).not.toHaveProperty(
      "budget_key",
    );
  });
});

describe("the key behind each harness's models", () => {
  const draft = draftFromConnection(stored);

  it("names the connection key, the viewer's own key, or why there is none", () => {
    const none = familyModelSources(draft, CAPS, [], stored);
    expect(none.map((s) => [s.family, s.usable])).toEqual([
      ["claude", false],
      ["codex", true],
      ["copilot", false],
    ]);
    expect(none[0].note).toMatch(/own login.*cannot be listed.*by hand/);
    expect(none[1].note).toMatch(/connection's Inference API key/);
    expect(none[2].note).toMatch(/you have none.*Your keys.*by hand/);
    const mine = familyModelSources(draft, CAPS, [key("personal_chat", "copilot")], stored);
    expect(mine[2]).toMatchObject({ usable: true });
    expect(mine[2].note).toBe("Copilot is listed and tested with your personal chat key ****abcd.");
    // Another harness's key, or a passthrough key, does not list Copilot's models.
    const other = [key("personal_chat", "claude"), key("passthrough", null)];
    expect(familyModelSources(draft, CAPS, other, stored)[2].usable).toBe(false);
    // Without a stored connection key there is nothing to list Codex with.
    expect(familyModelSources(draft, CAPS, [], { ...stored, api_key: null })[1].usable).toBe(false);
  });

  it("keeps a model added by hand for a harness whose models were not listed", () => {
    const rows = [
      {
        id: "claude-opus-5",
        harnesses: ["claude" as const],
        defaults: [],
        auto: false,
        details: {},
      },
      {
        id: "openai:gpt-5-retired",
        harnesses: ["codex" as const],
        defaults: [],
        auto: false,
        details: {},
      },
    ];
    const listed: DiscoveredModel[] = [
      {
        id: "openai:gpt-6-luna",
        display_name: null,
        provider: null,
        backing_model: null,
        vendor_family: "openai",
        wire_api: "responses",
        tools: null,
        vision: null,
        reasoning: null,
        context_window: null,
        unusable: null,
        harnesses: ["codex"],
      },
    ];
    // Only Codex was listed: Claude's hand-added model stays, Codex's retired one goes.
    const merged = mergeDiscovery(rows, listed, ["codex"]);
    expect(merged.removed).toEqual(["openai:gpt-5-retired"]);
    expect(merged.rows.map((row) => row.id)).toEqual(["claude-opus-5", "openai:gpt-6-luna"]);
    // An older server names no sources: every harness counts as listed.
    expect(mergeDiscovery(rows, listed).removed).toEqual(["claude-opus-5", "openai:gpt-5-retired"]);
  });
});

describe("your keys", () => {
  it("lists one key per harness that needs one, per gateway", () => {
    const other = { ...stored, id: "c2", name: "Other", access: { claude: "personal_key" } };
    const groups = personKeyGroups([stored, other as ManagedConnection], [], CAPS);
    expect(groups).toHaveLength(1);
    expect(groups[0].rows.map((row) => [row.family, row.kind, row.connections])).toEqual([
      ["claude", "passthrough", ["Team"]],
      ["claude", "personal_chat", ["Other"]],
      ["copilot", "personal_chat", ["Team"]],
    ]);
    expect(groups[0].rows.every(personKeyMissing)).toBe(true);
    expect(personKeyHint(groups[0].rows[0], "Claude")).toBe(
      "Team runs Claude on your own login. Add your Claude passthrough key: without it those " +
        "sessions are refused.",
    );
    expect(personKeyHint(groups[0].rows[2], "Copilot")).toMatch(
      /on your personal chat key\. Add your Copilot personal chat key/,
    );
  });

  it("uses a gateway-wide passthrough key until a harness has its own", () => {
    const wide = key("passthrough", null, "****wide");
    const groups = personKeyGroups([stored], [wide, key("personal_chat", "copilot")], CAPS);
    const [claude, copilot] = groups[0].rows;
    expect(groups[0].wide).toBe(wide);
    expect(claude.inherited).toBe(wide);
    expect(personKeyMissing(claude)).toBe(false);
    expect(personKeyHint(claude, "Claude")).toMatch(/gateway-wide passthrough key until you add/);
    expect(copilot.stored?.key).toBe("****abcd");
    expect(viewerKey([wide], ORIGIN, "passthrough", "codex")).toBe(wide);
    expect(viewerKey([wide], ORIGIN, "personal_chat", "codex")).toBeNull();
    const own = key("passthrough", "claude");
    expect(personKeyGroups([stored], [wide, own], CAPS)[0].rows[0]).toMatchObject({
      stored: own,
      inherited: null,
    });
  });

  it("keeps a key no connection needs, and skips a stored subscription connection", () => {
    const legacy = { ...stored, auth_mode: "subscription_passthrough" as const };
    const elsewhere = { ...key("personal_chat", "codex"), gateway_origin: "https://b.example.com" };
    const groups = personKeyGroups([legacy], [elsewhere], CAPS);
    expect(groups.map((group) => group.origin)).toEqual(["https://b.example.com"]);
    expect(personKeyHint(groups[0].rows[0], "Codex")).toBe(
      "No connection you can use needs this key now.",
    );
  });

  it("offers the gateways and key kinds that take personal keys", () => {
    const generic = {
      ...stored,
      id: "g",
      backend: "generic" as const,
      gateway_origin: "https://g.example.com",
    };
    expect(keyGatewayChoices([stored, generic], CAPS)).toEqual([
      { origin: ORIGIN, backend: "archestra", names: ["Team"] },
    ]);
    expect(keyKindsFor(CAPS, "claude", "archestra")).toEqual(["passthrough", "personal_chat"]);
    expect(keyKindsFor(CAPS, "copilot", "archestra")).toEqual(["personal_chat"]);
    expect(keyKindsFor(CAPS, "claude", "litellm")).toEqual(["personal_chat"]);
    // A typed gateway URL: whatever some backend allows.
    expect(keyKindsFor(CAPS, "codex")).toEqual(["passthrough", "personal_chat"]);
    expect(keyKindsFor(CAPS, "copilot", "generic")).toEqual([]);
  });

  it("renders a harness the server adds without a client change", () => {
    const more: ConnectionCapabilities = {
      ...CAPS,
      families: [...CAPS.families, { id: "gemini" as never, label: "Gemini" }],
      backends: {
        ...CAPS.backends,
        archestra: {
          ...CAPS.backends.archestra,
          ["gemini" as never]: ["connection_key", "personal_key"],
        },
      },
    };
    expect(allowedAccessModes(more, "archestra", "gemini" as never)).toEqual([
      "connection_key",
      "personal_key",
    ]);
    expect(keyKindsFor(more, "gemini" as never, "archestra")).toEqual(["personal_chat"]);
    expect(accessHint("personal_key", "Gemini", "gemini" as never)).toMatch(
      /providers and subscriptions mapped to it/,
    );
  });
});

describe("autoModelFamilies", () => {
  it("drops families that moved off the connection key since the stored result", () => {
    const connection: ManagedConnection = {
      ...stored,
      auto_models: {
        status: "failed",
        families: ["claude", "codex", "copilot"],
        message: "x",
        checked_at: 0,
      },
    };
    expect(autoModelFamilies(connection)).toEqual(["codex"]);
  });
});
