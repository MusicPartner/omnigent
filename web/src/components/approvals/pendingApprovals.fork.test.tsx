// Fork cases for the pending-approvals list: a changed question count and a deleted session.

import { renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Conversation } from "@/hooks/useConversations";
import * as sessionsApi from "@/lib/sessionsApi";

import { usePendingApprovalItems } from "./pendingApprovals";

vi.mock("@/lib/sessionsApi", async (importActual) => ({
  ...(await importActual<typeof sessionsApi>()),
  getSession: vi.fn(),
}));

function conversation(id: string): Conversation {
  return {
    id,
    title: "Deploy check",
    updated_at: 1_700_000_000,
    created_at: 1_700_000_000,
    pending_elicitations_count: 1,
  } as Conversation;
}

const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={new QueryClient()}>{children}</QueryClientProvider>
);

afterEach(() => {
  vi.mocked(sessionsApi.getSession).mockReset();
});

describe("usePendingApprovalItems — a session deleted after the list call", () => {
  const rows = ["sess_gone", "sess_live"].map((id) => conversation(id));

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

describe("usePendingApprovalItems — a changed number of questions", () => {
  it("reads the session again, with nothing else about the row changed", async () => {
    vi.mocked(sessionsApi.getSession).mockResolvedValue({ pendingElicitations: [] } as never);
    const row = conversation("sess_1");
    const { rerender } = renderHook(({ rows }) => usePendingApprovalItems(rows), {
      wrapper,
      initialProps: { rows: [row] },
    });
    await waitFor(() => expect(sessionsApi.getSession).toHaveBeenCalledTimes(1));
    rerender({ rows: [{ ...row, pending_elicitations_count: 2 }] });
    await waitFor(() => expect(sessionsApi.getSession).toHaveBeenCalledTimes(2));
  });
});
