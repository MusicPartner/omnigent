/**
 * The chat commands of GitHub Copilot's forms: a terminal, the SDK and ACP. Keep in step with
 * `omnigent/_fork/copilot_commands.py`.
 */

import type { SessionLiveMcpServers } from "@/hooks/useSessionLiveMcpServers";

/**
 * Whether a new client of `harness` reads the chat's history from the server, so that a new
 * session with less of that history is all that /clear, /rewind and a fork need. That is
 * Copilot's SDK and every ACP agent, whose session can also name no agent (`acp`).
 */
export function readsTheChat(harness: string | null | undefined): boolean {
  return harness === "copilot" || harness === "acp" || harness?.startsWith("acp:") === true;
}

/** Whether /clear and /rewind continue a session on `harness` in a new one of the server. */
export function clearsIntoNewSession(harness: string | null): boolean {
  return harness === "copilot-native" || readsTheChat(harness);
}

/**
 * Whether /mcp asks a running session on `harness` for its servers. An ACP agent that cannot
 * tell answers so, and its rows stay as the host lists them.
 */
export function reportsLiveMcp(harness: string | null): boolean {
  return harness === "copilot-native" || readsTheChat(harness);
}

/** What Enable and Disable of /mcp do in Copilot's terminal; nothing for any other session. */
export function copilotTerminalMcpNote(
  harness: string | null,
  answer: SessionLiveMcpServers | null,
  canToggle: boolean,
): string | undefined {
  return harness === "copilot-native" && canToggle && answer?.can_toggle
    ? "Enable and Disable run GitHub Copilot’s /mcp in this session’s terminal. The choice holds for all folders, not only for this session."
    : undefined;
}

/** Whether the server can wake a session on `harness` with a saved timer, as /loop does. */
export function takesLoopTimers(harness: string): boolean {
  return harness === "copilot-native" || readsTheChat(harness);
}
