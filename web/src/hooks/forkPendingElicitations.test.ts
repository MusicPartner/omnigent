import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";
import type { SessionUpdatesFrame } from "@/lib/sessionUpdatesSocket";
import { observePendingElicitationCounts } from "./forkPendingElicitations";

function frame(type: "snapshot" | "changed", counts: Record<string, number>): SessionUpdatesFrame {
  const items = Object.entries(counts).map(([id, pending_elicitations_count]) => ({
    id,
    pending_elicitations_count,
  }));
  return { type, items } as unknown as SessionUpdatesFrame;
}

describe("observePendingElicitationCounts", () => {
  it("invalidates a session's inbox questions only when its count changes", () => {
    const queryClient = new QueryClient();
    const invalidate = vi.spyOn(queryClient, "invalidateQueries").mockResolvedValue();
    const counts = new Map<string, number>();

    observePendingElicitationCounts(counts, queryClient, frame("snapshot", { a: 0 }));
    observePendingElicitationCounts(counts, queryClient, frame("changed", { a: 0 }));
    expect(invalidate).not.toHaveBeenCalled();

    observePendingElicitationCounts(counts, queryClient, frame("changed", { a: 2 }));
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["inbox-elicitations", "a"] });
  });

  it("forgets sessions that are removed or leave a snapshot", () => {
    const queryClient = new QueryClient();
    const counts = new Map<string, number>([
      ["a", 1],
      ["b", 1],
    ]);

    observePendingElicitationCounts(counts, queryClient, {
      type: "removed",
      ids: ["a"],
    } as unknown as SessionUpdatesFrame);
    expect([...counts.keys()]).toEqual(["b"]);

    observePendingElicitationCounts(counts, queryClient, frame("snapshot", { c: 1 }));
    expect([...counts.keys()]).toEqual(["c"]);
  });
});
