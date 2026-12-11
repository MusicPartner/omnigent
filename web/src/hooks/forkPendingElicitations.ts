import { useEffect } from "react";
import { type QueryClient, useQueryClient } from "@tanstack/react-query";
import type { SessionListWireItem } from "@/lib/sessionListCache";
import { sessionUpdatesSocket, type SessionUpdatesFrame } from "@/lib/sessionUpdatesSocket";

/** Last streamed pending-question count per watched session. */
export type PendingElicitationCounts = Map<string, number>;

/** Inbox snapshot queries are keyed by count; explicit invalidation also covers cached rows. */
export function observePendingElicitationCounts(
  counts: PendingElicitationCounts,
  queryClient: QueryClient,
  frame: SessionUpdatesFrame,
): void {
  if (frame.type === "removed") {
    for (const id of frame.ids) counts.delete(id);
    return;
  }
  if (frame.type !== "snapshot" && frame.type !== "changed") return;
  const items: SessionListWireItem[] = frame.items;
  for (const item of items) {
    const count = item.pending_elicitations_count ?? 0;
    const previous = counts.get(item.id);
    counts.set(item.id, count);
    if (previous !== undefined && previous !== count) {
      void queryClient.invalidateQueries({ queryKey: ["inbox-elicitations", item.id] });
    }
  }
  if (frame.type === "snapshot") {
    const watchedIds = new Set(items.map((item) => item.id));
    for (const id of counts.keys()) {
      if (!watchedIds.has(id)) counts.delete(id);
    }
  }
}

/** Refetch a session's inbox questions when its streamed pending count changes. */
export function useForkPendingElicitations(): void {
  const queryClient = useQueryClient();
  useEffect(() => {
    const counts: PendingElicitationCounts = new Map();
    return sessionUpdatesSocket.subscribe((frame) =>
      observePendingElicitationCounts(counts, queryClient, frame),
    );
  }, [queryClient]);
}
