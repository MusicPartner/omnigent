// "Run in background" for GitHub Copilot's forms; the runner's part is `copilot_shells.py`.
import { useSessionAgent } from "@/hooks/useAgents";
import { copilotCompactRoute } from "@/lib/forkCopilotCommandsCompact";
import { useChatStore } from "@/store/chatStore";

/** Whether Copilot can move the command that a session on `harness` waits for. */
export function copilotMovesToBackground(harness: string | null): boolean {
  return harness === "copilot-native" || harness === "copilot";
}

/** Why Copilot over ACP cannot, while it works; undefined for every other agent. */
export function useNoMoveReason(sessionId: string | null): string | undefined {
  const harness = useChatStore((s) => s.sessionHarness);
  const works = useChatStore(
    (s) => s.status === "streaming" || ["running", "waiting"].includes(s.sessionStatus),
  );
  const { data: agent } = useSessionAgent(sessionId);
  // Only Copilot's CLI over ACP takes /compact as a message.
  return works && copilotCompactRoute(harness, agent?.harness) === "message"
    ? "GitHub Copilot can't do this over ACP. Send a message instead: it then lets the command run on."
    : undefined;
}
