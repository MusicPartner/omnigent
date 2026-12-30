import { afterEach, expect, it, vi } from "vitest";
import { startCopilotGoal } from "@/lib/forkCopilotCommandsGoal";
import { sendTypedCopilotGoal } from "./forkCopilotCommandsGoalComposer";

vi.mock("@/lib/forkCopilotCommandsGoal", () => ({
  COPILOT_GOAL_NOTE: "note",
  startCopilotGoal: vi.fn(),
}));

afterEach(() => vi.clearAllMocks());

it.each([
  { name: "clears a started goal", refused: null, now: "/goal x", errors: [null], cleared: 1 },
  { name: "keeps text typed since", refused: null, now: "/goal y", errors: [null], cleared: 0 },
  {
    name: "keeps a refused goal, with the reason",
    refused: "Busy",
    now: "/goal x",
    errors: [null, "Busy"],
    cleared: 0,
  },
])("$name", async ({ refused, now, errors, cleared }) => {
  vi.mocked(startCopilotGoal).mockResolvedValueOnce(refused);
  const send = vi.fn();
  const composer = {
    typed: vi.fn(() => now).mockReturnValueOnce("/goal x"),
    showError: vi.fn(),
    clear: vi.fn(),
  };

  await sendTypedCopilotGoal("x", send, composer);

  expect(startCopilotGoal).toHaveBeenCalledExactlyOnceWith("x", send);
  expect(composer.showError.mock.calls).toEqual(errors.map((reason) => [reason]));
  expect(composer.clear).toHaveBeenCalledTimes(cleared);
});
