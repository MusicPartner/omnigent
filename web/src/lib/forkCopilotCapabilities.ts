/** The modes a Copilot session reported at start (label written by its runner), if any. */
export const COPILOT_CAPABILITIES_LABEL = "omnigent.copilot_capabilities";

interface CopilotCapabilityRecord {
  permission: string[];
  execution: string[];
  applied: [string | null, string | null];
}

export function copilotCapabilities(
  labels: Record<string, string> | null | undefined,
): CopilotCapabilityRecord | null {
  const raw = labels?.[COPILOT_CAPABILITIES_LABEL];
  if (!raw) return null;
  try {
    const record = JSON.parse(raw) as CopilotCapabilityRecord;
    return Array.isArray(record.permission) &&
      Array.isArray(record.execution) &&
      Array.isArray(record.applied)
      ? record
      : null;
  } catch {
    return null;
  }
}

/** Keep the options a running session offers; an unreported session keeps them all. */
export function filterOffered<T extends { value: string }>(
  options: readonly T[],
  offered: readonly string[] | undefined,
): readonly T[] {
  return offered ? options.filter((option) => offered.includes(option.value)) : options;
}

/** One line naming the modes the session actually runs with, e.g. "assisted · plan". */
export function appliedModesText(record: CopilotCapabilityRecord | null): string | null {
  if (!record) return null;
  const [permission, execution] = record.applied;
  return permission || execution ? `${permission ?? "?"} · ${execution ?? "?"}` : null;
}
