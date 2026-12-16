import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const { authenticatedFetchMock } = vi.hoisted(() => ({ authenticatedFetchMock: vi.fn() }));
vi.mock("@/lib/identity", async (importOriginal) => ({
  ...(await importOriginal<typeof IdentityModule>()),
  authenticatedFetch: authenticatedFetchMock,
}));
import type * as IdentityModule from "@/lib/identity";
import { TooltipProvider } from "@/components/ui/tooltip";
import { RunnerOfflineError } from "@/hooks/useWorkspaceChangedFiles";
import { FlatFileList } from "./FlatFileList";
import { RunnerWakeHint } from "./RunnerWakeHint";

afterEach(() => {
  cleanup();
  authenticatedFetchMock.mockReset();
});

function renderWithClient(ui: React.ReactNode, client = new QueryClient()) {
  return { client, ...render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>) };
}

describe("RunnerWakeHint", () => {
  it("shows the asleep hint for a session whose runner went offline", () => {
    renderWithClient(
      <TooltipProvider>
        <FlatFileList
          files={undefined}
          isLoading={false}
          isError
          error={new RunnerOfflineError()}
          runnerWentOffline
          onFileSelect={vi.fn()}
          showHidden={false}
          onShowHidden={vi.fn()}
          searchQuery=""
          sort="alpha"
          conversationId="conv_idle"
        />
      </TooltipProvider>,
    );

    expect(screen.getByText(/agent is asleep/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Wake" })).toBeInTheDocument();
    expect(screen.queryByText(/no workspace changes yet/i)).not.toBeInTheDocument();
  });

  it("calls the wake route, shows progress, then refetches the workspace queries", async () => {
    let finishWake: (response: Response) => void = () => {};
    authenticatedFetchMock.mockReturnValue(
      new Promise<Response>((resolve) => {
        finishWake = resolve;
      }),
    );
    const { client } = renderWithClient(<RunnerWakeHint conversationId="conv/idle" />);
    const invalidate = vi.spyOn(client, "invalidateQueries");

    fireEvent.click(screen.getByRole("button", { name: "Wake" }));

    await screen.findByText(/waking agent/i);
    expect(authenticatedFetchMock).toHaveBeenCalledWith("/v1/sessions/conv%2Fidle/runner/wake", {
      method: "POST",
      retryRateLimited: true,
    });
    finishWake(new Response(null, { status: 202 }));
    await waitFor(() => expect(invalidate).toHaveBeenCalled());
  });

  it("reports a failed wake and keeps the button", async () => {
    authenticatedFetchMock.mockResolvedValue(new Response(null, { status: 503 }));
    renderWithClient(<RunnerWakeHint conversationId="conv_idle" />);

    fireEvent.click(screen.getByRole("button", { name: "Wake" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/could not wake/i);
    expect(screen.getByRole("button", { name: "Wake" })).toBeInTheDocument();
  });
});
