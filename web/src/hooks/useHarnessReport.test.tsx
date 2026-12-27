import { act, renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/identity", () => ({ authenticatedFetch: vi.fn() }));

import { authenticatedFetch } from "@/lib/identity";
import { useCopilotTerminalRow, useHarnessVersions } from "@/hooks/useHarnessReport";

const REPORT_ROW = {
  harness: "claude",
  display: "Claude",
  installed_version: "2.1.160",
  minimum_version: "2.1.161",
  latest_version: null,
  latest_source: null,
  latest_error: null,
  status: "too-old",
  can_update: true,
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

function requestedUrls(): string[] {
  return vi.mocked(authenticatedFetch).mock.calls.map(([url]) => String(url));
}

describe("useHarnessVersions", () => {
  beforeEach(() => {
    vi.mocked(authenticatedFetch).mockReset();
    vi.mocked(authenticatedFetch).mockImplementation(async () =>
      json({ object: "harness_report", host_id: "host-1", harnesses: [REPORT_ROW] }),
    );
  });

  it("sends no request while the feature is off", () => {
    renderHook(() => useHarnessVersions("host-1", false), { wrapper: wrapper() });
    expect(authenticatedFetch).not.toHaveBeenCalled();
  });

  it("gives the terminal Copilot's card the version its terminal runs", async () => {
    const shared = {
      ...REPORT_ROW,
      harness: "acp:copilot-cli",
      installed_version: "1.0.129",
      status: "ok",
      cannot_start: null,
      terminal: { installed_version: "1.0.81", status: "ok", cannot_start: "Too old." },
    };
    vi.mocked(authenticatedFetch).mockImplementation(async () =>
      json({ object: "harness_report", host_id: "host-1", harnesses: [shared] }),
    );
    const { result } = renderHook(
      () => ({
        versions: useHarnessVersions("host-1", true),
        terminal: useCopilotTerminalRow("host-1", true),
      }),
      { wrapper: wrapper() },
    );
    await waitFor(() => expect(result.current.terminal.row).toBeDefined());

    expect(result.current.terminal.row?.cannot_start).toBe("Too old.");
    // One report, one request.
    expect(requestedUrls()).toHaveLength(1);
    const shown = (harness: string) => {
      const row = result.current.versions.forHarness(harness)?.row;
      return [row?.installed_version, row?.cannot_start];
    };
    expect(shown("copilot-native")).toEqual(["1.0.81", "Too old."]);
    expect(shown("acp:copilot-cli")).toEqual(["1.0.129", null]);
  });

  it("loads installed versions on open, without a registry check", async () => {
    const { result } = renderHook(() => useHarnessVersions("host-1", true), {
      wrapper: wrapper(),
    });
    await waitFor(() => expect(result.current.forHarness("claude-native")).not.toBeNull());
    expect(requestedUrls()).toEqual(["/v1/hosts/host-1/harnesses/report"]);
    expect(result.current.checkedAt).toBeNull();
    expect(result.current.checkWarning).toBeNull();
  });

  it("runs the latest-version check on request and records when it ran", async () => {
    const { result } = renderHook(() => useHarnessVersions("host-1", true), {
      wrapper: wrapper(),
    });
    await waitFor(() => expect(result.current.forHarness("claude-native")).not.toBeNull());
    vi.mocked(authenticatedFetch).mockImplementation(async () =>
      json({
        object: "harness_report",
        host_id: "host-1",
        harnesses: [{ ...REPORT_ROW, latest_checked_at: "2026-12-16T22:47:03+00:00" }],
      }),
    );
    act(() => result.current.checkForUpdates());
    await waitFor(() => expect(result.current.checkedAt).not.toBeNull());
    expect(requestedUrls()).toContain("/v1/hosts/host-1/harnesses/report?check_latest=true");
  });

  it("hides the feature for a host that predates the report", async () => {
    vi.mocked(authenticatedFetch).mockImplementation(async () =>
      json({ code: "harness_report_unsupported", detail: "update omnigent" }, 409),
    );
    const { result } = renderHook(() => useHarnessVersions("host-1", true), {
      wrapper: wrapper(),
    });
    await waitFor(() => expect(result.current.hidden).toBe(true));
    expect(result.current.forHarness("claude-native")).toBeNull();
    expect(result.current.checkWarning).toBeNull();
  });

  it("takes the header check time from a cached report, without a check", async () => {
    const checkedAt = "2026-12-16T22:47:03+00:00";
    vi.mocked(authenticatedFetch).mockImplementation(async () =>
      json({
        object: "harness_report",
        host_id: "host-1",
        harnesses: [{ ...REPORT_ROW, latest_checked_at: checkedAt }],
      }),
    );
    const { result } = renderHook(() => useHarnessVersions("host-1", true), {
      wrapper: wrapper(),
    });
    await waitFor(() => expect(result.current.checkedAt).not.toBeNull());
    expect(result.current.checkedAt).toBe(Date.parse(checkedAt));
    expect(requestedUrls()).toEqual(["/v1/hosts/host-1/harnesses/report"]);
  });

  it("keeps a refused update on its own row until the user forces it", async () => {
    vi.mocked(authenticatedFetch).mockImplementation(async (url: unknown) => {
      if (String(url).endsWith("/update")) {
        return json({ code: "sessions_running", running_sessions: 2 }, 409);
      }
      return json({ object: "harness_report", host_id: "host-1", harnesses: [REPORT_ROW] });
    });
    const { result } = renderHook(() => useHarnessVersions("host-1", true), {
      wrapper: wrapper(),
    });
    await waitFor(() => expect(result.current.forHarness("claude-native")).not.toBeNull());
    act(() => result.current.forHarness("claude-native")?.onUpdate());
    await waitFor(() => expect(result.current.forHarness("claude-native")?.busy).not.toBeNull());
    expect(result.current.forHarness("claude-native")?.busy).toEqual({ runningSessions: 2 });
    expect(result.current.forHarness("codex")).toBeNull();
  });

  describe("after a refused update", () => {
    function updateRequests() {
      return vi
        .mocked(authenticatedFetch)
        .mock.calls.filter(([url]) => String(url).endsWith("/update"))
        .map(([url, init]) => ({
          url: String(url),
          force: JSON.parse(String((init as RequestInit).body)).force as boolean,
        }));
    }

    beforeEach(() => {
      vi.mocked(authenticatedFetch).mockImplementation(async (url: unknown, init?: unknown) => {
        if (String(url).endsWith("/update")) {
          const { force } = JSON.parse(String((init as RequestInit).body));
          return force
            ? json({ status: "ok", version_before: "2.1.160", version_after: "2.1.161" })
            : json({ code: "sessions_running", running_sessions: 2 }, 409);
        }
        return json({ object: "harness_report", host_id: "any", harnesses: [REPORT_ROW] });
      });
    });

    it("forces the update on the host that refused it", async () => {
      const { result } = renderHook(() => useHarnessVersions("host-1", true), {
        wrapper: wrapper(),
      });
      await waitFor(() => expect(result.current.forHarness("claude-native")).not.toBeNull());
      act(() => result.current.forHarness("claude-native")?.onUpdate());
      await waitFor(() => expect(result.current.forHarness("claude-native")?.busy).not.toBeNull());

      act(() => result.current.forHarness("claude-native")?.onUpdateAnyway());
      await waitFor(() => expect(result.current.forHarness("claude-native")?.busy).toBeNull());
      expect(updateRequests()).toEqual([
        { url: "/v1/hosts/host-1/harnesses/claude/update", force: false },
        { url: "/v1/hosts/host-1/harnesses/claude/update", force: true },
      ]);
    });

    it("does not carry the refusal to another host", async () => {
      const { result, rerender } = renderHook(({ hostId }) => useHarnessVersions(hostId, true), {
        wrapper: wrapper(),
        initialProps: { hostId: "host-1" },
      });
      await waitFor(() => expect(result.current.forHarness("claude-native")).not.toBeNull());
      act(() => result.current.forHarness("claude-native")?.onUpdate());
      await waitFor(() => expect(result.current.forHarness("claude-native")?.busy).not.toBeNull());

      rerender({ hostId: "host-2" });
      await waitFor(() => expect(result.current.forHarness("claude-native")).not.toBeNull());
      expect(result.current.forHarness("claude-native")?.busy).toBeNull();

      rerender({ hostId: "host-1" });
      await waitFor(() =>
        expect(result.current.forHarness("claude-native")?.busy).toEqual({ runningSessions: 2 }),
      );
    });

    it("does not carry a failed update to another host", async () => {
      vi.mocked(authenticatedFetch).mockImplementation(async (url: unknown) =>
        String(url).endsWith("/update")
          ? json({ detail: "the installer exited with 1" }, 500)
          : json({ object: "harness_report", host_id: "any", harnesses: [REPORT_ROW] }),
      );
      const { result, rerender } = renderHook(({ hostId }) => useHarnessVersions(hostId, true), {
        wrapper: wrapper(),
        initialProps: { hostId: "host-1" },
      });
      await waitFor(() => expect(result.current.forHarness("claude-native")).not.toBeNull());
      act(() => result.current.forHarness("claude-native")?.onUpdate());
      await waitFor(() =>
        expect(result.current.forHarness("claude-native")?.failure).not.toBeNull(),
      );

      rerender({ hostId: "host-2" });
      await waitFor(() => expect(result.current.forHarness("claude-native")).not.toBeNull());
      expect(result.current.forHarness("claude-native")?.failure).toBeNull();
    });
  });

  it("checks another host's versions only when asked, not because the last host was checked", async () => {
    const { result, rerender } = renderHook(({ hostId }) => useHarnessVersions(hostId, true), {
      wrapper: wrapper(),
      initialProps: { hostId: "host-1" },
    });
    await waitFor(() => expect(result.current.forHarness("claude-native")).not.toBeNull());
    act(() => result.current.checkForUpdates());
    await waitFor(() =>
      expect(requestedUrls()).toContain("/v1/hosts/host-1/harnesses/report?check_latest=true"),
    );

    rerender({ hostId: "host-2" });
    await waitFor(() => expect(requestedUrls()).toContain("/v1/hosts/host-2/harnesses/report"));
    expect(requestedUrls()).not.toContain("/v1/hosts/host-2/harnesses/report?check_latest=true");
  });

  it("keeps the footers while the first latest-version check loads", async () => {
    const { result } = renderHook(() => useHarnessVersions("host-1", true), {
      wrapper: wrapper(),
    });
    await waitFor(() => expect(result.current.forHarness("claude-native")).not.toBeNull());
    vi.mocked(authenticatedFetch).mockImplementation(() => new Promise<Response>(() => {}));
    act(() => result.current.checkForUpdates());

    await waitFor(() => expect(result.current.checking).toBe(true));
    expect(result.current.forHarness("claude-native")).not.toBeNull();
  });

  it("does not show another host's versions while a host's report loads", async () => {
    const { result, rerender } = renderHook(({ hostId }) => useHarnessVersions(hostId, true), {
      wrapper: wrapper(),
      initialProps: { hostId: "host-1" },
    });
    await waitFor(() => expect(result.current.forHarness("claude-native")).not.toBeNull());
    vi.mocked(authenticatedFetch).mockImplementation(() => new Promise<Response>(() => {}));
    rerender({ hostId: "host-2" });

    expect(result.current.forHarness("claude-native")).toBeNull();
  });
});
