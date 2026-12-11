import { act, renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Conversation } from "@/hooks/useConversations";
import { type InboxItem, collectInboxItems } from "@/lib/inbox";
import { resetLocalElicitationResolutionsForTests } from "@/lib/localElicitationResolutions";
import * as sessionsApi from "@/lib/sessionsApi";

import { useApprovalVerdicts, usePendingApprovalItems } from "./pendingApprovals";

vi.mock("@/lib/sessionsApi", async (importActual) => ({
  ...(await importActual<typeof sessionsApi>()),
  approve: vi.fn(),
  getSession: vi.fn(),
}));

function conversation(): Conversation {
  return {
    id: "sess_1",
    title: "Deploy check",
    updated_at: 1_700_000_000,
    created_at: 1_700_000_000,
    pending_elicitations_count: 1,
  } as Conversation;
}

/** One waiting prompt under `elicitationId`, asking about `message`. */
function promptItems(elicitationId: string, message: string): InboxItem[] {
  return collectInboxItems([
    {
      row: conversation(),
      pendingElicitations: [
        { elicitation_id: elicitationId, params: { message, mode: "form", requested_schema: {} } },
      ],
    },
  ]);
}

const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={new QueryClient()}>{children}</QueryClientProvider>
);

/** A promise the test settles by hand, to land a late rejection. */
function deferred() {
  let reject!: (error: unknown) => void;
  const promise = new Promise((_resolve, fail) => {
    reject = fail;
  });
  return { promise, reject };
}

afterEach(() => {
  resetLocalElicitationResolutionsForTests();
  vi.mocked(sessionsApi.approve).mockReset();
  vi.mocked(sessionsApi.getSession).mockReset();
});

describe("usePendingApprovalItems — a session deleted after the list call", () => {
  const rows = ["sess_gone", "sess_live"].map((id) => ({ ...conversation(), id }) as Conversation);

  it("skips the 404 row and still loads the others", async () => {
    vi.mocked(sessionsApi.getSession).mockImplementation(async (id) => {
      if (id === "sess_gone") throw new sessionsApi.ApiError("Not found", 404, null);
      return {
        id,
        pendingElicitations: [
          {
            elicitation_id: "eli_1",
            params: { message: "Run it", mode: "form", requested_schema: {} },
          },
        ],
      } as never;
    });
    const { result } = renderHook(() => usePendingApprovalItems(rows), { wrapper });
    await waitFor(() =>
      expect(result.current.snapshotQueries.every((q) => q.isSuccess)).toBe(true),
    );
    expect(result.current.items.map((item) => item.row.id)).toEqual(["sess_live"]);
    expect(result.current.snapshotQueries.some((q) => q.isError)).toBe(false);
  });

  it("still surfaces other errors", async () => {
    vi.mocked(sessionsApi.getSession).mockRejectedValue(
      new sessionsApi.ApiError("Boom", 500, null),
    );
    const { result } = renderHook(() => usePendingApprovalItems(rows.slice(0, 1)), {
      wrapper: ({ children }: { children: ReactNode }) => (
        <QueryClientProvider
          client={new QueryClient({ defaultOptions: { queries: { retryDelay: 0 } } })}
        >
          {children}
        </QueryClientProvider>
      ),
    });
    await waitFor(() => expect(result.current.snapshotQueries[0]?.isError).toBe(true));
  });
});

describe("useApprovalVerdicts — send failures belong to their request", () => {
  it("shows a failed send for its own request and not for a request that reuses its prompt id", async () => {
    const first = promptItems("eli_1", "Run command A");
    const second = promptItems("eli_1", "Run command B");
    vi.mocked(sessionsApi.approve).mockRejectedValueOnce(new TypeError("Failed to fetch"));
    const { result, rerender } = renderHook(
      ({ items }: { items: InboxItem[] }) => useApprovalVerdicts(items, "1"),
      { initialProps: { items: first }, wrapper },
    );

    await act(async () => {
      result.current.makeSubmit(first[0]!)("eli_1", "accept");
    });
    await waitFor(() => expect(result.current.failureFor(first[0]!)).not.toBeNull());

    rerender({ items: second });
    expect(result.current.failureFor(second[0]!)).toBeNull();
  });

  it("drops a late rejection for a prompt id that now names a different request", async () => {
    const first = promptItems("eli_1", "Run command A");
    const second = promptItems("eli_1", "Run command B");
    const late = deferred();
    vi.mocked(sessionsApi.approve).mockReturnValueOnce(late.promise as never);
    const { result, rerender } = renderHook(
      ({ items }: { items: InboxItem[] }) => useApprovalVerdicts(items, "1"),
      { initialProps: { items: first }, wrapper },
    );

    await act(async () => {
      result.current.makeSubmit(first[0]!)("eli_1", "accept");
    });
    rerender({ items: second });
    await act(async () => {
      late.reject(new TypeError("Failed to fetch"));
    });

    expect(result.current.failureFor(second[0]!)).toBeNull();
    expect(result.current.failureFor(first[0]!)).toBeNull();
  });

  it("still shows a late rejection for the request that was sent", async () => {
    const first = promptItems("eli_1", "Run command A");
    const late = deferred();
    vi.mocked(sessionsApi.approve).mockReturnValueOnce(late.promise as never);
    const { result } = renderHook(
      ({ items }: { items: InboxItem[] }) => useApprovalVerdicts(items, "1"),
      { initialProps: { items: first }, wrapper },
    );

    await act(async () => {
      result.current.makeSubmit(first[0]!)("eli_1", "accept");
    });
    await act(async () => {
      late.reject(new TypeError("Failed to fetch"));
    });

    expect(result.current.failureFor(first[0]!)).toMatchObject({ reason: "offline" });
  });
});
