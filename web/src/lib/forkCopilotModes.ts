/**
 * The permission modes of GitHub Copilot, one name per mode, for each form it runs in: a terminal,
 * the SDK and ACP. Keep in step with `omnigent/_fork/copilot_started_modes.py`.
 */
import { isCopilotAccountHarness } from "@/lib/forkCopilotAccount";
import type { NativeHarnessMode, PermissionModeConcept } from "@/lib/nativeHarnessModes";

const PERMISSION_LABEL = "omnigent.copilot_permission_mode";
const EXECUTION_LABEL = "omnigent.copilot_execution_mode";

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
  session: { labels?: Record<string, string> | null } | null | undefined,
): string | null {
  const permission = session?.labels?.[PERMISSION_LABEL];
  return permission ? copilotModeName(permission, session?.labels?.[EXECUTION_LABEL]) : null;
}

/** `modes` for a form of Copilot, else `other`. */
export function forCopilot<T, U>(harness: string | null | undefined, modes: T, other: U): T | U {
  return harness && isCopilotAccountHarness(harness) ? modes : other;
}
