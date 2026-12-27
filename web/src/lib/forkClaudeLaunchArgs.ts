// "Manual" for Claude Code: with no flag it starts in the person's `defaultMode`, else in `auto`.
// An agent file's own `permission_mode` beats an untouched picker.
import { useMemo } from "react";
import { agentRootName } from "@/lib/forkHarness";
import {
  CLAUDE_NATIVE_DEFAULT_PERMISSION_MODE,
  claudePermissionModeFromSession,
} from "@/lib/claudePermissionMode";
import { nativeAgentHasCapability, nativeCodingAgentForHarness } from "@/lib/nativeCodingAgents";

/** Whether an untouched "Manual" also replaces the `defaultMode` in the person's own settings. */
const UNTOUCHED_MANUAL_BEATS_DEFAULT_MODE = true;

// The server keeps approval itself for a Factory role and refuses any flag sent with its fork.
const FACTORY_ROLE_LABELS = ["omnigent.project_identity_id", "omnigent.role_approval_required"];
const STOCK_CLAUDE_AGENT = nativeCodingAgentForHarness("claude-native")?.agentName;
const flag = (mode: string) => ["--permission-mode", mode];
// Options that name one Claude conversation. A fork's request never repeats them.
const CONVERSATION_FLAG =
  /^(--(session-id|resume|continue|from-pr|teleport|fork-session)(=|$)|-[rc])/;

/** Agents whose "Manual" the person picked in New Chat, by ID. */
const pickedInNewChat = new Set<string | null>();

/** Record a permission pick made in New Chat's picker. */
export function markClaudeModePick(agentId: string | null): void {
  pickedInNewChat.add(agentId);
}

/** The stock agent's file names no mode; the web can't see into any other agent's file. */
const isStockClaude = (name: string) => agentRootName(name) === STOCK_CLAUDE_AGENT;

/**
 * New Chat's extra create fields for Manual. A pick, or the stock agent, sends the flag. Another
 * agent's untouched picker sends `automatic_approval: false` with an explicit null for the args,
 * so the server adds the flag unless the agent file names a mode.
 */
export function claudeManualFields(
  agent: (Parameters<typeof nativeAgentHasCapability>[0] & { id: string }) | undefined,
  mode: string,
  smartRouting: boolean,
): { terminal_launch_args?: string[] | null; automatic_approval?: false } {
  if (smartRouting || mode !== CLAUDE_NATIVE_DEFAULT_PERMISSION_MODE) return {};
  if (!agent || !nativeAgentHasCapability(agent, "permissionMode")) return {};
  if (pickedInNewChat.has(agent.id)) return { terminal_launch_args: flag(mode) };
  if (!UNTOUCHED_MANUAL_BEATS_DEFAULT_MODE) return {};
  if (isStockClaude(agent.name)) return { terminal_launch_args: flag(mode) };
  return { automatic_approval: false, terminal_launch_args: null };
}

interface ForkSource {
  agentName?: string | null;
  subAgentName?: string | null;
  labels?: Record<string, string | null> | null;
  terminalLaunchArgs?: string[] | null;
}

/** A session-start screen's create, which reads the agent file's mode if no args are sent. */
function createArgs(
  mode: string,
  pickedNow: boolean,
  remembered: { terminalLaunchArgs?: string[] },
  agent: { name: string } | null | undefined,
): string[] | undefined {
  if (mode !== CLAUDE_NATIVE_DEFAULT_PERMISSION_MODE) return flag(mode);
  if (pickedNow || remembered.terminalLaunchArgs?.length) return flag(mode);
  // The web can see an agent file's mode only for the stock agent.
  const known = UNTOUCHED_MANUAL_BEATS_DEFAULT_MODE && agent && isStockClaude(agent.name);
  return known ? flag(mode) : undefined;
}

/**
 * A fork, which reads no agent file. The server copies a same-agent source's args only when none
 * are sent, so a sent mode travels with all of them: creation then checks what the fork starts
 * with. Where the whole list can't be sent, an untouched picker sends nothing.
 */
function forkArgs(
  mode: string,
  picked: boolean,
  source: ForkSource | null | undefined,
  agent: { name: string } | null | undefined,
): string[] | undefined {
  const manual = mode === CLAUDE_NATIVE_DEFAULT_PERMISSION_MODE;
  const role = FACTORY_ROLE_LABELS.some((label) => label in (source?.labels ?? {}));
  if (manual && role) return picked ? [] : undefined;
  if (!picked && !(manual && UNTOUCHED_MANUAL_BEATS_DEFAULT_MODE)) return undefined;
  const alone = picked ? flag(mode) : undefined;
  // Still loading, or a sub-agent's session, whose `agentName` isn't the bound agent's.
  if (!source?.agentName || source.subAgentName || !agent) return alone;
  // Another agent takes none of the source's args, and a role's fork only the server's.
  if (agentRootName(source.agentName) !== agentRootName(agent.name) || role) return flag(mode);
  const args = source.terminalLaunchArgs ?? [];
  if (!picked && namesStricterMode(args) && claudePermissionModeFromSession(source) !== mode) {
    return undefined;
  }
  return args.some((arg) => CONVERSATION_FLAG.test(arg)) ? alone : withMode(args, mode);
}

/**
 * *args* with *mode* in place of whatever mode they name. The server compares a fork's args with
 * its source's apart from the mode, to drop the source's on another host.
 */
function withMode(args: string[], mode: string): string[] {
  const end = args.includes("--") ? args.indexOf("--") : args.length;
  const kept: string[] = [];
  for (let i = 0; i < end; i += 1) {
    if (args[i] === "--permission-mode") {
      if (i + 1 < end && !args[i + 1].startsWith("-")) i += 1;
    } else if (
      args[i] !== "--dangerously-skip-permissions" &&
      !args[i].startsWith("--permission-mode=")
    ) {
      kept.push(args[i]);
    }
  }
  return [...kept, ...flag(mode), ...args.slice(end)];
}

/**
 * Whether launch args name a mode stricter than Manual, in either spelling. The picker reads only
 * the two-word one, so an untouched "Manual" must not replace the other.
 */
function namesStricterMode(args: string[]): boolean {
  return ["plan", "dontAsk"].some(
    (mode) =>
      args.includes(`--permission-mode=${mode}`) ||
      args.some((arg, i) => arg === "--permission-mode" && args[i + 1] === mode),
  );
}

/**
 * The launch args the run settings send for Claude Code, or `undefined` to leave them to the
 * server. Only a session-start screen passes `remembered`; the fork dialog forks `source`.
 */
export function useClaudeArgs(
  mode: string,
  touched: { permission: boolean },
  remembered: { terminalLaunchArgs?: string[] } | undefined,
  source: ForkSource | null | undefined,
  agent: { name: string } | null | undefined,
): string[] | undefined {
  const args = remembered
    ? createArgs(mode, touched.permission, remembered, agent)
    : forkArgs(mode, touched.permission, source, agent);
  const key = JSON.stringify(args ?? null);
  // The dialog reports again when this array changes, so it changes only with its contents: the
  // agent and session objects can be new on every render.
  return useMemo(() => (JSON.parse(key) as string[] | null) ?? undefined, [key]);
}
