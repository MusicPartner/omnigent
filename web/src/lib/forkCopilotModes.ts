/**
 * The permission modes of GitHub Copilot, one name per mode, for each form it runs in: a terminal,
 * the SDK and ACP. Keep in step with `omnigent/_fork/copilot_started_modes.py`.
 */
import { claudePermissionModeFromSession } from "@/lib/claudePermissionMode";
import { isCopilotAccountHarness } from "@/lib/forkCopilotAccount";
import type { NativeHarnessMode, PermissionModeConcept } from "@/lib/nativeHarnessModes";

const HARNESS_LABEL = "omnigent.unattended_harness";
const TERMINAL_MODE_LABEL = "omnigent.copilot_terminal_mode";
const SUBAGENT_DISPLAY_MODE_LABEL = "omnigent.copilot_subagent_display_mode";
const PERMISSION_LABEL = "omnigent.copilot_permission_mode";
const EXECUTION_LABEL = "omnigent.copilot_execution_mode";
/** Added to the name of a running chat's permission mode; keep in step with `shown_mode`. */
const AUTOPILOT = "+autopilot";

/** The mode nobody has to watch, which a new automation starts with. */
export const COPILOT_AUTOMATION_MODE = "assisted";
export const COPILOT_DEFAULT_PERMISSION_MODE = "manual";
/** The server keeps a Copilot mode as session labels, so no mode has launch arguments. */
export const COPILOT_PERMISSION_MODES: NativeHarnessMode[] = [
  {
    value: "manual",
    label: "Manual",
    description: "Asks before each command and change",
    args: [],
  },
  {
    value: "assisted",
    label: "Assisted",
    description: "Copilot reviews each action and asks when it is unsure",
    args: [],
  },
  {
    value: "plan",
    label: "Plan",
    description: "Makes a plan before it changes anything",
    args: [],
  },
  {
    value: "allow-all",
    label: "Allow all",
    description: "Runs everything without asking",
    args: [],
  },
];

export const COPILOT_MODE_CONCEPTS: Record<string, PermissionModeConcept> = {
  manual: "manual",
  assisted: "automatic",
  plan: "read-only",
  "allow-all": "full-access",
};

/** One name for a permission and an execution mode, as the server names the pair. */
export function copilotModeName(permission: string, execution: string | undefined): string {
  return execution === "plan" && permission !== "allow-all" ? "plan" : permission;
}

/** The mode of a Copilot session, or `null` for one without a stored mode. */
export function copilotModeFromSession(
  session: { labels?: Record<string, string | null> | null } | null | undefined,
): string | null {
  const permission = session?.labels?.[PERMISSION_LABEL];
  return permission
    ? copilotModeName(permission, session?.labels?.[EXECUTION_LABEL] ?? undefined)
    : null;
}

/** The mode a fork starts in: its source's while it runs the same agent, else the default. */
export function forkedCopilotMode(
  source: Parameters<typeof copilotModeFromSession>[0],
  sameAgent: boolean,
): string {
  return (sameAgent && copilotModeFromSession(source)) || COPILOT_DEFAULT_PERMISSION_MODE;
}

/**
 * What a running chat can change to: a new start of Copilot applies it, with the same chat. Allow
 * all is chosen when a chat starts, as Claude Code's bypass is.
 */
export const COPILOT_RUNNING_MODES = COPILOT_PERMISSION_MODES.map((mode) =>
  mode.value === "allow-all"
    ? { ...mode, disabled: true, description: "Choose it when you start or fork a chat" }
    : { value: mode.value, label: mode.label },
);

type SessionLike = Parameters<typeof claudePermissionModeFromSession>[0] & {
  harness?: string | null;
};

/** Whether a running session is GitHub Copilot. An ACP session names its agent in a label only. */
export function isCopilotSession(session: SessionLike | null | undefined): boolean {
  const harness = session?.labels?.[HARNESS_LABEL] ?? session?.harness;
  return !!harness && isCopilotAccountHarness(harness);
}

/**
 * The mode a session runs in, or `null` when it is not known. A person can change the mode in
 * Copilot's terminal, which its label reports; the mode chosen here stays the limit.
 */
export function permissionModeFromSession(session: SessionLike | null | undefined): string | null {
  if (!isCopilotSession(session)) return claudePermissionModeFromSession(session);
  const stored = copilotModeFromSession(session);
  const autopilot = session?.labels?.[EXECUTION_LABEL] === "autopilot" ? AUTOPILOT : "";
  return (
    session?.labels?.[TERMINAL_MODE_LABEL] ??
    session?.labels?.[SUBAGENT_DISPLAY_MODE_LABEL] ??
    (stored && stored + autopilot)
  );
}

/** What the page calls the mode of a running chat, e.g. "Assisted · Autopilot". */
export function copilotRunningModeLabel(mode: string): string {
  if (mode === "autopilot") return "Autopilot"; // asked for by a goal, and not yet confirmed
  const permission = mode.replace(AUTOPILOT, "");
  const label =
    COPILOT_PERMISSION_MODES.find(({ value }) => value === permission)?.label ?? permission;
  return permission === mode ? label : `${label} · Autopilot`;
}

/** A permission chip's menu, whose options can be shown without being offered. */
export interface PermissionChip {
  options: readonly { value: string; label: string; disabled?: boolean; description?: string }[];
  value: string;
  label: string;
}

/** The permission chip of a running Copilot chat in *mode*. */
export function copilotPermissionChip(mode: string): PermissionChip {
  return { options: COPILOT_RUNNING_MODES, value: mode, label: copilotRunningModeLabel(mode) };
}

/** The effort Copilot's terminal works with, as it reported. */
export function copilotTerminalEffort(session: SessionLike | null | undefined): string | undefined {
  return session?.labels?.["omnigent.copilot_terminal_effort"] ?? undefined;
}

/** `modes` for a form of Copilot, else `other`. */
export function forCopilot<T, U>(harness: string | null | undefined, modes: T, other: U): T | U {
  return harness && isCopilotAccountHarness(harness) ? modes : other;
}
