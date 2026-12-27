// "Manual" for Claude Code: with no flag it starts in the person's `defaultMode`, else in `auto`.
// An agent file's own `permission_mode` beats an untouched picker. A picker shows the mode the
// session starts in, or says that the web can't tell.
import { useEffect, useMemo, useState } from "react";
import { agentRootName } from "@/lib/forkHarness";
import {
  CLAUDE_NATIVE_DEFAULT_PERMISSION_MODE,
  CLAUDE_NATIVE_PERMISSION_MODES,
  claudePermissionModeFromSession,
} from "@/lib/claudePermissionMode";
import { nativeAgentHasCapability, nativeCodingAgentForHarness } from "@/lib/nativeCodingAgents";

// Picker texts that are no mode: neither the web nor the request decides it, or (New Chat) an
// agent file the web can't see does, with Manual where it names none.
const UNKNOWN_MODE = "Not known";
const AGENT_MODE = "Agent's mode";

// The server keeps approval itself for a Factory role and refuses any flag sent with its fork.
const FACTORY_ROLE_LABELS = ["omnigent.project_identity_id", "omnigent.role_approval_required"];
const STOCK_CLAUDE_AGENT = nativeCodingAgentForHarness("claude-native")?.agentName;
const flag = (mode: string) => ["--permission-mode", mode];
// Options that name one Claude conversation. A fork's request never repeats them.
const CONVERSATION_FLAG =
  /^(--(session-id|resume|continue|from-pr|teleport|fork-session)(=|$)|-[rc])/;

/** The stock agent's file names no mode; the web can't see into any other agent's file. */
const isStockClaude = (name: string) => agentRootName(name) === STOCK_CLAUDE_AGENT;

type NewChatAgent = (Parameters<typeof nativeAgentHasCapability>[0] & { id: string }) | undefined;

/** A parked New Chat draft's mode picks, by agent ID, held for the draft's slot. */
const parkedPicks = new WeakMap<object, Set<string | null>>();

/**
 * New Chat's extra create fields for Manual. A pick, or the stock agent, sends the flag. Another
 * agent's untouched picker sends `automatic_approval: false` with an explicit null for the args,
 * so the server adds the flag unless the agent file names a mode.
 */
function createFields(
  agent: NewChatAgent,
  mode: string,
  smartRouting: boolean,
  picks: ReadonlySet<string | null>,
): { terminal_launch_args?: string[] | null; automatic_approval?: false } {
  if (smartRouting || mode !== CLAUDE_NATIVE_DEFAULT_PERMISSION_MODE) return {};
  if (!agent || !nativeAgentHasCapability(agent, "permissionMode")) return {};
  if (picks.has(agent.id) || isStockClaude(agent.name)) return { terminal_launch_args: flag(mode) };
  return { automatic_approval: false, terminal_launch_args: null };
}

/**
 * New Chat's side of Manual: what its picker shows in place of `mode` when its create names none,
 * and the create's fields. A pick belongs to the draft it was made in: a parked draft brings it
 * back, and the next draft starts without it.
 */
export function useClaudeNewChatMode(
  slot: { draft: object | null },
  agent: NewChatAgent,
  mode: string,
  smartRouting: boolean,
) {
  const [picks] = useState(() => (slot.draft && parkedPicks.get(slot)) || new Set<string | null>());
  useEffect(() => void parkedPicks.set(slot, picks), [slot, picks]);
  // Picking the "default" that is already set changes no other state, so the pick renders.
  const [, setPickCount] = useState(0);
  const manualFields = (picked: NewChatAgent, pickedMode: string, routed: boolean) =>
    createFields(picked, pickedMode, routed, picks);
  const fields = manualFields(agent, mode, smartRouting);
  return {
    unknownMode: "automatic_approval" in fields ? AGENT_MODE : null,
    markModePick: (agentId: string | null) => {
      picks.add(agentId);
      setPickCount(picks.size);
    },
    manualFields,
  };
}

/** The fork dialog's options: "Not known" is listed only while the picker shows it. */
export function claudeModeOptions(shown: string) {
  if (shown !== UNKNOWN_MODE) return CLAUDE_NATIVE_PERMISSION_MODES;
  const description = "Claude Code's own settings decide. Pick a mode to set it.";
  return [{ value: shown, label: shown, description }, ...CLAUDE_NATIVE_PERMISSION_MODES];
}

interface ForkSource {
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
  return agent && isStockClaude(agent.name) ? flag(mode) : undefined;
}

/** The mode the server's copy of a source's `args` starts in, in any spelling. */
function copiedMode(args: string[]): string {
  const options = args.includes("--") ? args.slice(0, args.indexOf("--")) : args;
  if (options.includes("--dangerously-skip-permissions")) return "bypassPermissions";
  const at = options.indexOf("--permission-mode");
  if (at >= 0 && options[at + 1]) return options[at + 1];
  const joined = options.find((arg) => arg.startsWith("--permission-mode="));
  return joined?.slice("--permission-mode=".length) ?? UNKNOWN_MODE;
}

const isRole = (source: ForkSource | null | undefined) =>
  FACTORY_ROLE_LABELS.some((label) => label in (source?.labels ?? {}));

/**
 * A fork, which reads no agent file. The server copies a same-agent source's args only when none
 * are sent, so a sent mode travels with all of them: creation then checks what the fork starts
 * with. Where the whole list can't be sent, an untouched picker sends nothing.
 */
function forkArgs(
  mode: string,
  picked: boolean,
  source: ForkSource | null | undefined,
  sameAgent: boolean,
  continuation: boolean,
): string[] | undefined {
  const manual = mode === CLAUDE_NATIVE_DEFAULT_PERMISSION_MODE;
  const role = isRole(source);
  if (manual && role) return picked ? [] : undefined;
  if (!picked && !manual) return undefined;
  const alone = picked ? flag(mode) : undefined;
  // The source is still loading.
  if (!source) return alone;
  // Another agent takes none of the source's args, and a role's fork only the server's.
  if (!sameAgent || role) return flag(mode);
  const args = source.terminalLaunchArgs ?? [];
  const stricter = ["plan", "dontAsk"].includes(copiedMode(args));
  // An untouched picker never undoes a stricter mode, and gives a continuation of the same chat
  // only a mode its source is recorded in.
  const kept = !picked && (stricter || continuation);
  if (kept && claudePermissionModeFromSession(source) !== mode) return undefined;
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
 * The launch args the run settings send for Claude Code (`undefined` leaves them to the server),
 * and what the picker shows. Only a session-start screen passes `remembered`; the fork dialog
 * forks `source`, into its own agent when `sameAgent`; `continuation` when it carries the chat on.
 */
export function useClaudeArgs(
  mode: string,
  touched: { permission: boolean },
  remembered: { terminalLaunchArgs?: string[] } | undefined,
  source: ForkSource | null | undefined,
  agent: { name: string } | null | undefined,
  sameAgent: boolean,
  continuation = false,
): { args: string[] | undefined; shown: string } {
  const sent = remembered
    ? createArgs(mode, touched.permission, remembered, agent)
    : forkArgs(mode, touched.permission, source, sameAgent, continuation);
  // Where nothing is sent: a role's own fork starts in the source's mode, which the picker was
  // seeded with; another same-agent fork starts in what the server copies.
  let shown = mode;
  if (!sent && (remembered || !sameAgent)) shown = UNKNOWN_MODE;
  else if (!sent && !isRole(source)) shown = copiedMode(source?.terminalLaunchArgs ?? []);
  const key = JSON.stringify(sent ?? null);
  // The dialog reports again when this array changes, so it changes only with its contents: the
  // agent and session objects can be new on every render.
  const args = useMemo(() => (JSON.parse(key) as string[] | null) ?? undefined, [key]);
  return { args, shown };
}
