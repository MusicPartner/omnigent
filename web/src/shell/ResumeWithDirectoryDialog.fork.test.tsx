// Fork cases for a Windows source directory, kept out of the upstream
// `ResumeWithDirectoryDialog.test.tsx`.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type * as SessionsApiModule from "@/lib/sessionsApi";
import { getSessionSlim, launchRunner } from "@/lib/sessionsApi";
import type { Session } from "@/lib/types";
import { ResumeWithDirectoryDialog } from "./ResumeWithDirectoryDialog";

vi.mock("@/hooks/useHosts", () => {
  const hosts = { data: [{ host_id: "host_src", name: "laptop", owner: "me", status: "online" }] };
  return { useHosts: () => hosts };
});
vi.mock("@/hooks/useHostFilesystem", () => ({
  useHostFilesystem: () => ({ data: undefined, isPlaceholderData: false }),
}));
vi.mock("@/hooks/useDirectorySessions", () => ({ useDirectorySessions: () => ({ data: [] }) }));
vi.mock("@/hooks/RunnerHealthProvider", () => ({ useRunnerHealthRegistration: () => new Map() }));
vi.mock("@/hooks/useRecentWorkspaces", () => ({
  useRecentWorkspaces: () => ({ recent: [], addRecent: vi.fn() }),
}));
// Heavy child with its own tests.
vi.mock("./WorkspacePathField", () => ({ WorkspacePathField: () => null }));
vi.mock("@/lib/sessionsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof SessionsApiModule>()),
  getSessionSlim: vi.fn(),
  launchRunner: vi.fn(),
  updateSession: vi.fn(async () => ({})),
}));

afterEach(cleanup);

describe("ResumeWithDirectoryDialog", () => {
  it("binds a Windows source directory in its own spelling without a mismatch warning", async () => {
    vi.mocked(getSessionSlim).mockResolvedValue({
      id: "conv_src",
      hostId: "host_src",
      workspace: "C:\\Users\\Alice\\Repo",
      gitBranch: null,
      labels: {},
      items: [],
    } as unknown as Session);

    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <ResumeWithDirectoryDialog
          open
          onOpenChange={() => {}}
          sessionId="conv_clone"
          sourceSessionId="conv_src"
          serverUrl="http://localhost:5173"
        />
      </QueryClientProvider>,
    );
    const bindBtn = await screen.findByTestId("resume-dir-bind-button");
    await waitFor(() => expect((bindBtn as HTMLButtonElement).disabled).toBe(false));
    expect(screen.queryByTestId("resume-dir-mismatch-warning")).toBeNull();
    fireEvent.click(bindBtn);

    await waitFor(() =>
      expect(launchRunner).toHaveBeenCalledWith(
        "host_src",
        "conv_clone",
        "C:\\Users\\Alice\\Repo",
        undefined,
      ),
    );
  });
});
