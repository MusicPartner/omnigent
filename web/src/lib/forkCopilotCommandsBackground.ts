// "Run in background" for GitHub Copilot's forms; the runner's part is `copilot_shells.py`.
import { copilotCompactRoute } from "@/lib/forkCopilotCommandsCompact";

/** Whether Copilot can move the command that a session on `harness` waits for. */
export function copilotMovesToBackground(harness: string | null): boolean {
  return harness === "copilot-native" || harness === "copilot";
}

/** Why Copilot over ACP cannot; undefined for every other agent. */
export function noBackgroundMoveReason(
  harness: string | null,
  agentHarness: string | null | undefined,
): string | undefined {
  // Only Copilot's CLI over ACP takes /compact as a message.
  return copilotCompactRoute(harness, agentHarness) === "message"
    ? "GitHub Copilot can't do this over ACP. Send a message instead: it then lets the command run on."
    : undefined;
}
