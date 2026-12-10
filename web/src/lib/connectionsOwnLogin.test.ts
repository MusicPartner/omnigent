import { describe, expect, it } from "vitest";
import {
  buildCreateBody,
  buildPatchBody,
  draftFromConnection,
  emptyManagedDraft,
  familyAccess,
  familyAccessChoices,
  familyAccessRows,
  managedDraftProblem,
  passthroughKeyHint,
  passthroughKeyRows,
  withBackend,
  withFamilyAccess,
} from "./connectionsForm";
import type { ManagedConnection, PassthroughKey } from "./connectionsApi";

const archestra = {
  ...emptyManagedDraft(),
  name: "Team",
  gatewayUrl: "https://gateway.example.com",
  backend: "archestra" as const,
  apiKey: "vk-example",
  harnesses: ["claude", "codex", "copilot"] as ManagedConnection["harnesses"],
};

const stored = {
  id: "c1",
  name: "Team",
  scope: "shared",
  gateway_url: "https://gateway.example.com",
  gateway_origin: "https://gateway.example.com",
  backend: "archestra",
  route: "",
  models: [],
  harnesses: ["claude", "codex", "copilot"],
  api_key: "****cdef",
  budget_key: null,
  auth_mode: "virtual_key",
  own_login: ["claude"],
} satisfies ManagedConnection;

describe("own login per harness", () => {
  it("asks about Claude and Codex on Archestra, shared or personal, never Copilot", () => {
    expect(familyAccessRows(archestra)).toEqual(["claude", "codex"]);
    expect(familyAccessRows({ ...archestra, shared: true })).toEqual(["claude", "codex"]);
    expect(familyAccessRows({ ...archestra, backend: "litellm" })).toEqual([]);
    expect(familyAccessRows({ ...archestra, harnesses: ["copilot"] })).toEqual([]);
  });

  it("offers the stored-key subscription form for Claude on a personal connection only", () => {
    expect(familyAccessChoices(archestra, "claude")).toContain("subscription_passthrough");
    expect(familyAccessChoices({ ...archestra, shared: true }, "claude")).toEqual([
      "virtual_key",
      "own_login",
    ]);
    expect(familyAccessChoices(archestra, "codex")).toEqual(["virtual_key", "own_login"]);
  });

  it("sends own_login for the chosen families and keeps the connection key for the rest", () => {
    const draft = withFamilyAccess({ ...archestra, shared: true }, "claude", "own_login");
    expect(familyAccess(draft, "claude")).toBe("own_login");
    expect(familyAccess(draft, "codex")).toBe("virtual_key");
    expect(managedDraftProblem(draft, "create")).toBeNull();
    const body = buildCreateBody(draft);
    expect(body.own_login).toEqual(["claude"]);
    expect(body).not.toHaveProperty("auth_mode");
    expect(body.harnesses).toEqual(["claude", "codex", "copilot"]);
    expect(buildCreateBody(archestra)).not.toHaveProperty("own_login");
  });

  it("drops own login for a harness the connection no longer serves, or off Archestra", () => {
    const draft = withFamilyAccess(
      withFamilyAccess(archestra, "claude", "own_login"),
      "codex",
      "own_login",
    );
    expect(buildCreateBody({ ...draft, harnesses: ["claude"] }).own_login).toEqual(["claude"]);
    expect(buildCreateBody(withBackend(draft, "litellm"))).not.toHaveProperty("own_login");
  });

  it("sends own_login in an update only when it changed, also when emptied", () => {
    const draft = draftFromConnection(stored);
    expect(draft.ownLogin).toEqual(["claude"]);
    expect(buildPatchBody(draft, stored)).not.toHaveProperty("own_login");
    expect(buildPatchBody(withFamilyAccess(draft, "codex", "own_login"), stored).own_login).toEqual(
      ["claude", "codex"],
    );
    expect(
      buildPatchBody(withFamilyAccess(draft, "claude", "virtual_key"), stored).own_login,
    ).toEqual([]);
  });

  it("switches between own login and the stored-key subscription form without sending both", () => {
    const personal = { ...stored, scope: "personal" } satisfies ManagedConnection;
    const subscription = withFamilyAccess(
      draftFromConnection(personal),
      "claude",
      "subscription_passthrough",
    );
    expect(subscription.harnesses).toEqual(["claude"]);
    const patch = buildPatchBody(subscription, personal);
    expect(patch.auth_mode).toBe("subscription_passthrough");
    expect(patch.own_login).toEqual([]);
    const back = withFamilyAccess(subscription, "claude", "own_login");
    expect(back.authMode).toBe("virtual_key");
    expect(buildCreateBody(back).own_login).toEqual(["claude"]);
  });
});

describe("your passthrough keys", () => {
  const key = {
    id: "k1",
    gateway_origin: "https://gateway.example.com",
    key: "****abcd",
  } satisfies PassthroughKey;

  it("lists one row per gateway of an own-login connection and says a key is needed", () => {
    const codex = {
      ...stored,
      id: "c2",
      name: "Mine",
      own_login: ["codex"],
    } satisfies ManagedConnection;
    const plain = { ...stored, id: "c3", name: "Plain", own_login: [] } satisfies ManagedConnection;
    const rows = passthroughKeyRows([stored, codex, plain], []);
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({
      origin: "https://gateway.example.com",
      stored: null,
      connections: ["Team", "Mine"],
      families: ["claude", "codex"],
    });
    expect(passthroughKeyHint(rows[0])).toMatch(
      /Team, Mine runs Claude and Codex on your own login\. Add your Archestra passthrough key/,
    );
  });

  it("shows a stored key, and keeps one no connection needs so it can be removed", () => {
    const other = { ...key, id: "k2", gateway_origin: "https://other.example.com" };
    const rows = passthroughKeyRows([stored], [key, other]);
    expect(rows.map((row) => [row.origin, row.stored?.key ?? null])).toEqual([
      ["https://gateway.example.com", "****abcd"],
      ["https://other.example.com", "****abcd"],
    ]);
    expect(passthroughKeyHint(rows[0])).toBe("Team runs Claude on your own login.");
    expect(passthroughKeyHint(rows[1])).toMatch(/No connection you can use needs this key/);
  });

  it("needs no key for a connection without own login, such as a stored subscription one", () => {
    const legacy = {
      ...stored,
      scope: "personal",
      auth_mode: "subscription_passthrough",
      own_login: [],
    } satisfies ManagedConnection;
    expect(passthroughKeyRows([legacy], [])).toEqual([]);
  });
});
