/** /compact of GitHub Copilot's forms; apart from the other commands, which `forkHarness` reads. */
import { resolveMentionHarness } from "@/lib/composerMentions";
import { isCopilotAccountHarness } from "@/lib/forkCopilotAccount";

/** The forms whose /compact takes no text behind it, by the name an error shows. */
export const COMPACTS_WITHOUT_TEXT: Readonly<Record<string, string>> = {
  copilot: "GitHub Copilot (SDK)",
  "copilot-native": "GitHub Copilot",
};

/**
 * How /compact reaches a session without a terminal: as a `control` event for the SDK, and as a
 * `message` for ACP, whose Copilot CLI runs the command itself. `null` for any other session.
 */
export function copilotCompactRoute(
  sessionHarness: string | null,
  agentHarness: string | null | undefined,
): "control" | "message" | null {
  const harness = resolveMentionHarness(sessionHarness, agentHarness);
  if (harness === "copilot") return "control";
  return harness?.startsWith("acp:") && isCopilotAccountHarness(harness) ? "message" : null;
}
