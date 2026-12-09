import { describe, expect, it } from "vitest";

import { sessionsNotice } from "./connectionsApi";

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
