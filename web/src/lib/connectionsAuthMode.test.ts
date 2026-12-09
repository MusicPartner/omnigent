import { describe, expect, it } from "vitest";
import {
  buildCreateBody,
  buildPatchBody,
  draftFromConnection,
  emptyManagedDraft,
  managedDraftProblem,
  withAuthMode,
} from "./connectionsForm";
import type { ManagedConnection } from "./connectionsApi";

const archestra = {
  ...emptyManagedDraft(),
  name: "Mine",
  gatewayUrl: "https://gateway.example.com",
  backend: "archestra" as const,
  apiKey: "pk-example",
};

describe("connection auth mode", () => {
  it("makes a subscription connection Claude only and sends its mode", () => {
    const draft = withAuthMode(archestra, "subscription_passthrough");
    expect(draft.harnesses).toEqual(["claude"]);
    expect(managedDraftProblem(draft, "create")).toBeNull();
    expect(buildCreateBody(draft).auth_mode).toBe("subscription_passthrough");
  });

  it("leaves a plain create body without the field", () => {
    expect(buildCreateBody(archestra)).not.toHaveProperty("auth_mode");
  });

  it("refuses a subscription connection off Archestra or shared", () => {
    const draft = withAuthMode(archestra, "subscription_passthrough");
    expect(managedDraftProblem({ ...draft, backend: "litellm" }, "create")).toMatch(/Archestra/);
    expect(managedDraftProblem({ ...draft, shared: true }, "create")).toMatch(/personal/);
  });

  it("sends the mode in an update only when it changed", () => {
    const stored = {
      id: "c1",
      name: "Mine",
      scope: "personal",
      gateway_url: "https://gateway.example.com",
      backend: "archestra",
      route: "",
      models: [],
      harnesses: ["claude"],
      api_key: "****cdef",
      budget_key: null,
      auth_mode: "subscription_passthrough",
    } satisfies ManagedConnection;
    const draft = draftFromConnection(stored);
    expect(draft.authMode).toBe("subscription_passthrough");
    expect(buildPatchBody(draft, stored)).not.toHaveProperty("auth_mode");
    expect(buildPatchBody(withAuthMode(draft, "virtual_key"), stored).auth_mode).toBe(
      "virtual_key",
    );
  });
});
