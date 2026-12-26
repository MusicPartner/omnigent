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
  labels?: Record<string, string | null> | null;
  terminalLaunchArgs?: string[] | null;
}

function forkArgs(
  mode: string,
  pickedNow: boolean,
  remembered: { terminalLaunchArgs?: string[] } | undefined,
  source: ForkSource | null | undefined,
  agent: { name: string } | null | undefined,
): string[] | undefined {
  if (mode !== CLAUDE_NATIVE_DEFAULT_PERMISSION_MODE) {
    return pickedNow || remembered ? flag(mode) : undefined;
  }
  const picked = pickedNow || !!remembered?.terminalLaunchArgs?.length;
  if (FACTORY_ROLE_LABELS.some((label) => label in (source?.labels ?? {}))) {
    return picked ? [] : undefined;
  }
  if (picked) return flag(mode);
  if (!UNTOUCHED_MANUAL_BEATS_DEFAULT_MODE || !agent) return undefined;
  // A same-agent fork copies the source's args, so a mode they name stays.
  const copiesMode =
    source?.agentName === agent.name &&
    source.terminalLaunchArgs?.includes("--permission-mode") &&
    claudePermissionModeFromSession(source) !== mode;
  return isStockClaude(agent.name) && !copiesMode ? flag(mode) : undefined;
}

/**
 * The launch args the fork dialog's run settings send for Claude Code, or `undefined` to leave
 * them to the server. An untouched Manual is sent only for the stock agent: the web can't see
 * whether another agent's file names a mode.
 */
export function useClaudeArgs(
  mode: string,
  touched: { permission: boolean },
  remembered: { terminalLaunchArgs?: string[] } | undefined,
  source: ForkSource | null | undefined,
  agent: { name: string } | null | undefined,
): string[] | undefined {
  const key = JSON.stringify(forkArgs(mode, touched.permission, remembered, source, agent) ?? null);
  // The dialog reports again when this array changes, so it changes only with its contents: the
  // agent and session objects can be new on every render.
  return useMemo(() => (JSON.parse(key) as string[] | null) ?? undefined, [key]);
}
