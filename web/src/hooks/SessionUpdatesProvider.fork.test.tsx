import { act, cleanup, render } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { SessionUpdatesFrame } from "@/lib/sessionUpdatesSocket";

const listeners: ((frame: SessionUpdatesFrame) => void)[] = [];
vi.mock("@/lib/sessionUpdatesSocket", () => ({
  sessionUpdatesSocket: {
    start: vi.fn(),
    stop: vi.fn(),
    refreshRouting: vi.fn(),
    setWatched: vi.fn(),
    subscribe: (listener: (frame: SessionUpdatesFrame) => void) => {
      listeners.push(listener);
      return () => listeners.splice(listeners.indexOf(listener), 1);
    },
    subscribeStatus: () => () => {},
    isConnected: () => false,
  },
}));

import { SessionUpdatesProvider } from "./SessionUpdatesProvider";

afterEach(cleanup);

function send(frame: SessionUpdatesFrame): void {
  act(() => {
    for (const listener of [...listeners]) listener(frame);
  });
}

function inboxInvalidations(invalidate: { mock: { calls: unknown[][] } }): unknown[] {
  return invalidate.mock.calls
    .map(([filters]) => filters)
    .filter((filters) => JSON.stringify(filters).includes("inbox-elicitations"));
}

describe("SessionUpdatesProvider pending questions", () => {
  it("refetches a session's inbox questions only when its streamed count changes", () => {
    const client = new QueryClient();
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/inbox"]}>
          <SessionUpdatesProvider>{null}</SessionUpdatesProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const invalidate = vi.spyOn(client, "invalidateQueries");

    send({ type: "snapshot", items: [{ id: "conv_a", pending_elicitations_count: 1 }] });
    send({ type: "changed", items: [{ id: "conv_a", pending_elicitations_count: 1, title: "x" }] });
    expect(inboxInvalidations(invalidate)).toEqual([]);

    send({ type: "changed", items: [{ id: "conv_a", pending_elicitations_count: 2 }] });
    expect(inboxInvalidations(invalidate)).toEqual([
      { queryKey: ["inbox-elicitations", "conv_a"] },
    ]);
  });
});
