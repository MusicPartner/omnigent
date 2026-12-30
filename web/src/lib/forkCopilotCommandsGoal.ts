/**
 * /goal of GitHub Copilot's forms. Copilot's own /goal turns Autopilot on, which only a person may
 * choose. So here a goal is that mode choice, with the server's checks, and a message behind it.
 */
import { toast } from "sonner";
import { useChatStore } from "@/store/chatStore";

/** What the Goal dialog says about Copilot; keep in step with `copilot_running_mode.AUTOPILOT`. */
export const COPILOT_GOAL_NOTE =
  "Copilot works in Autopilot for this, and stays in it until you choose another mode. If it " +
  "stops early, tell it to go on.";

const AUTOPILOT = "autopilot";
/** The chats whose goal is being started, so that a second Enter sends nothing. */
const starting = new Set<string>();

const inAutopilot = () => useChatStore.getState().claudePermissionMode.endsWith(`+${AUTOPILOT}`);

/**
 * Start a goal in the open chat: change it to Autopilot unless it is there, then `send` the goal.
 * Resolves to why it was refused, or to `null`.
 */
export async function startCopilotGoal(
  condition: string,
  send: (message: string) => void,
): Promise<string | null> {
  const { conversationId, setClaudePermissionMode } = useChatStore.getState();
  if (conversationId === null) return "Start the chat before you set a goal.";
  if (starting.has(conversationId)) return "The goal is being started.";
  starting.add(conversationId);
  try {
    if (!inAutopilot()) {
      await setClaudePermissionMode(AUTOPILOT, conversationId);
      if (useChatStore.getState().conversationId !== conversationId) {
        toast.error("The goal was not sent, because you left the chat. Start it again there.");
        return null;
      }
      // Another change of the mode can have replaced this one.
      if (!inAutopilot()) return "The goal was not sent: the chat is not in Autopilot.";
    }
  } catch (error) {
    return error instanceof Error ? error.message : "Unable to change the mode";
  } finally {
    starting.delete(conversationId);
  }
  send(`Keep working until this goal is met:\n\n${condition}`);
  return null;
}
