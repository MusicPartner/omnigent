// /goal and the Goal dialog of a GitHub Copilot chat: a refusal stays with the text it is about.
import type * as RunnerHealthProviderModule from "@/hooks/RunnerHealthProvider";
import type * as GoalModule from "@/lib/forkCopilotCommandsGoal";
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { startCopilotGoal } from "@/lib/forkCopilotCommandsGoal";
import { useChatStore } from "@/store/chatStore";
import { renderWithQueryClient } from "@/test/renderWithQueryClient";
import { Composer, shouldShowPermissionModeControl } from "./ChatPage";

vi.mock("@/lib/forkCopilotCommandsGoal", async (importOriginal) => ({
  ...(await importOriginal<typeof GoalModule>()),
  startCopilotGoal: vi.fn(),
}));
vi.mock("@/hooks/RunnerHealthProvider", async (importOriginal) => ({
  ...(await importOriginal<typeof RunnerHealthProviderModule>()),
  useSessionHostOnline: () => undefined,
}));

const start = vi.mocked(startCopilotGoal);
const BUSY = "GitHub Copilot is working.";
const input = () => screen.getByLabelText<HTMLTextAreaElement>("Message the agent");

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}", { status: 404 })),
  );
});

afterEach(() => {
  cleanup();
  start.mockReset();
  vi.unstubAllGlobals();
});

function open(harness: string) {
  const onSend = vi.fn();
  useChatStore.setState({ conversationId: "conv_goal", sessionHarness: harness });
  // An ACP session names its agent in the label only.
  const labels = {
    "omnigent.unattended_harness": harness === "acp" ? "acp:copilot-cli" : harness,
  };
  renderWithQueryClient(
    <MemoryRouter>
      <TooltipProvider>
        <Composer
          status="idle"
          isWorking={false}
          disabled={false}
          onSend={onSend}
          onNewSession={vi.fn()}
          onStop={vi.fn()}
          agents={undefined}
          selectedAgentId={null}
          permissionLevel={null}
          readOnlyReason={null}
          sendDisabledReason={null}
          effortLevels={[]}
          showEffort={false}
          showModels={false}
          modelPickerKind={null}
          codexModelOptions={[]}
          showCodexPlanMode={false}
          showClaudePermissionMode={shouldShowPermissionModeControl({ labels })}
          showClaudeGoalControl
        />
      </TooltipProvider>
    </MemoryRouter>,
  );
  return onSend;
}

function type(text: string) {
  fireEvent.change(input(), { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
}

it.each(["copilot", "acp", "copilot-native"])(
  "starts a typed goal in %s and keeps the text when it is refused",
  async (harness) => {
    const onSend = open(harness);
    start.mockResolvedValueOnce(BUSY).mockResolvedValueOnce(null);

    type("/goal All tests pass");
    expect(await screen.findByText(BUSY)).toBeInTheDocument();
    expect(input().value).toBe("/goal All tests pass");

    type("/goal All tests pass");
    await waitFor(() => expect(input().value).toBe(""));
    expect(start.mock.calls).toEqual([
      ["All tests pass", onSend],
      ["All tests pass", onSend],
    ]);
    expect(onSend).not.toHaveBeenCalled(); // the goal's own code sends, after the mode
  },
);

it("keeps the dialog open with the reason, and closes it when the goal has started", async () => {
  const onSend = open("copilot");
  start.mockResolvedValueOnce(BUSY).mockResolvedValueOnce(null);
  type("/goal");
  const dialog = await screen.findByRole("dialog", { name: "Goal" });
  expect(dialog).toHaveTextContent(/GitHub Copilot keeps working .* works in Autopilot/);

  fireEvent.change(screen.getByTestId("goal-condition"), { target: { value: "Ship it" } });
  fireEvent.click(screen.getByTestId("goal-start"));
  expect(await screen.findByText(BUSY)).toBeInTheDocument();
  expect(screen.getByTestId("goal-condition")).toHaveValue("Ship it");

  fireEvent.click(screen.getByTestId("goal-start"));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(start).toHaveBeenLastCalledWith("Ship it", onSend);
});
