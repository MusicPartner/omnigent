import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useWakeRunner } from "./useWakeRunner";

const fetchMock = vi.hoisted(() => vi.fn());
vi.mock("@/lib/identity", () => ({ authenticatedFetch: fetchMock }));
vi.mock("./RunnerHealthProvider", () => ({ useSessionRunnerOnline: () => false }));

let client: QueryClient;

function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  fetchMock.mockReset();
  fetchMock.mockResolvedValue(new Response("{}", { status: 200 }));
});

describe("useWakeRunner", () => {
  it("POSTs the wake for the session through the rate-limit retry", async () => {
    const { result } = renderHook(() => useWakeRunner("session 1"), { wrapper });

    result.current.mutate();

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(fetchMock).toHaveBeenCalledWith(
      "/v1/sessions/session%201/runner/wake",
      expect.objectContaining({ method: "POST", retryRateLimited: true }),
    );
  });

  it("reports a failed wake with its status", async () => {
    fetchMock.mockResolvedValue(new Response("{}", { status: 503 }));
    const { result } = renderHook(() => useWakeRunner("s1"), { wrapper });

    result.current.mutate();

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.error).toEqual(new Error("Wake failed: 503"));
  });
});
