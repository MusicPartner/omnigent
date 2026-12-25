import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  clearProjectConnection,
  createManagedConnection,
  deleteManagedConnection,
  discoverManagedConnectionModels,
  sessionsNotice,
  setProjectConnection,
  testManagedConnectionModel,
  updateManagedConnection,
} from "./connectionsApi";

const fetchMock = vi.hoisted(() => vi.fn());
vi.mock("./identity", () => ({ authenticatedFetch: fetchMock }));

beforeEach(() => {
  fetchMock.mockReset();
  fetchMock.mockImplementation(async () => new Response("{}", { status: 200 }));
});

describe("connection writes ride out a rate limit", () => {
  it("retries a create, discover, test and delete on their own", async () => {
    await createManagedConnection({ name: "gw", gateway_url: "https://gw.example" });
    await discoverManagedConnectionModels("conn-1");
    await testManagedConnectionModel("conn-1", "m", "chat");
    await deleteManagedConnection("conn-1");

    for (const [, init] of fetchMock.mock.calls) {
      expect(init).toMatchObject({ retryRateLimited: true });
      expect(init).not.toHaveProperty("replaces");
    }
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it("names each patched field as its own replacement key", async () => {
    await updateManagedConnection("conn-1", { name: "gw", api_key: null });

    expect(fetchMock).toHaveBeenCalledWith(
      "/v1/managed-connections/conn-1",
      expect.objectContaining({
        method: "PATCH",
        retryRateLimited: true,
        replaces: ["managed-connection:conn-1:name", "managed-connection:conn-1:api_key"],
      }),
    );
  });

  it("gives a bind and a clear of one project family the same replacement key", async () => {
    const body = { source: "managed", connection_id: "c1", enforce: true } as const;
    await setProjectConnection("p1", "claude", body);
    await clearProjectConnection("p1", "claude");

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/v1/projects/p1/connections/claude",
      expect.objectContaining({
        method: "PUT",
        retryRateLimited: true,
        replaces: "project:p1:connection:claude",
      }),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/v1/projects/p1/connections/claude",
      expect.objectContaining({
        method: "DELETE",
        retryRateLimited: true,
        replaces: "project:p1:connection:claude",
      }),
    );
  });
});

describe("sessionsNotice", () => {
  it("says nothing when no session used the connection", () => {
    expect(sessionsNotice(undefined)).toBe("");
    expect(sessionsNotice({ affected: 0, restarted: 0, stopped: 0, kept_running: 0 })).toBe("");
  });

  it("counts what happened to the sessions", () => {
    expect(sessionsNotice({ affected: 3, restarted: 1, stopped: 1, kept_running: 1 })).toBe(
      "3 sessions used it: 1 restarted, 1 stopped, 1 still running on the old key.",
    );
    expect(sessionsNotice({ affected: 1, restarted: 1, stopped: 0, kept_running: 0 })).toBe(
      "1 session used it: 1 restarted.",
    );
  });
});
