/**
 * The chat commands of GitHub Copilot's forms: a terminal, the SDK and ACP. Keep in step with
 * `omnigent/_fork/copilot_commands.py`.
 */

/**
 * Whether a new client of `harness` reads the chat's history from the server, so that a new
 * session with less of that history is all that /clear, /rewind and a fork need. That is
 * Copilot's SDK and every ACP agent, whose session can also name no agent (`acp`).
 */
export function readsTheChat(harness: string | null | undefined): boolean {
  return harness === "copilot" || harness === "acp" || harness?.startsWith("acp:") === true;
}

/** Whether /clear continues a session on `harness` in a new one that the server makes. */
export function clearsIntoNewSession(harness: string | null): boolean {
  return harness === "copilot-native" || readsTheChat(harness);
}

/** Whether the server can wake a session on `harness` with a saved timer, as /loop does. */
export function takesLoopTimers(harness: string): boolean {
  return harness === "copilot-native" || readsTheChat(harness);
}
