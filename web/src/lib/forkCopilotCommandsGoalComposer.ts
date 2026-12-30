/** How the chat's composer and its Goal dialog start a goal of GitHub Copilot's forms. */
import { COPILOT_GOAL_NOTE, startCopilotGoal } from "@/lib/forkCopilotCommandsGoal";

type Send = (message: string) => void;

/** What the Goal dialog of a Copilot chat has instead of the usual props. */
export const copilotGoalDialog = (send: Send) => ({
  onStartGoal: (condition: string) => startCopilotGoal(condition, send),
  backendLabel: "GitHub Copilot",
  note: COPILOT_GOAL_NOTE,
});

/** Start a typed goal. The text stays until the server has accepted the mode a goal runs in. */
export async function sendTypedCopilotGoal(
  condition: string,
  send: Send,
  composer: {
    typed: () => string | undefined;
    showError: (reason: string | null) => void;
    clear: () => void;
  },
): Promise<void> {
  const typed = composer.typed();
  composer.showError(null);
  const refused = await startCopilotGoal(condition, send);
  if (refused) composer.showError(refused);
  else if (composer.typed() === typed) composer.clear();
}
