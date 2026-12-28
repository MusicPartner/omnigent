/**
 * Fork rows for the Settings Harnesses page. The page reads them through its generic row seam:
 * the headless GitHub Copilot joins the grid, and Copilot ACP keeps its name among the ACP agents.
 */
import { FORK_HARNESS_NAMES, harnessTextName } from "@/lib/forkHarnessNames";
import type { Host } from "@/hooks/useHosts";
import { harnessStatus } from "@/lib/harnessFix";
import { isCopilotAccountHarness } from "@/lib/forkCopilotAccount";
import type { HarnessRow } from "@/lib/harnessRows";
import type { NativeModelOption } from "@/lib/types";

/** The Copilot SDK harness, a row of the main grid. */
export const COPILOT_SDK_ROW: HarnessRow = {
  harness: "copilot",
  // The row name is also the page title, the search result and the text of its errors.
  name: harnessTextName("copilot"),
  description:
    "GitHub’s coding agent without a terminal. Shows session cost when you use a GitHub account.",
  agentName: "copilot",
  kind: "sdk",
};

/** Fork rows added to the main grid after the native CLIs. */
export const FORK_GRID_ROWS: readonly HarnessRow[] = [COPILOT_SDK_ROW];

/** Display names of ACP agents the fork knows, by harness id; other agents are title-cased. */
export const FORK_ACP_DISPLAY_NAMES: Readonly<Record<string, string>> = {
  "acp:copilot-cli": FORK_HARNESS_NAMES["acp:copilot-cli"],
};

/** The names above, except where the catalog carries a person's own name for the entry. */
export function forkAcpDisplayNames(
  labels: Readonly<Record<string, string>>,
): Readonly<Record<string, string>> {
  const own = labels["acp:copilot-cli"];
  return own && own !== FORK_HARNESS_NAMES["acp:copilot-cli"] ? {} : FORK_ACP_DISPLAY_NAMES;
}

/**
 * Whether *harness* is an agent a person added. Omnigent knows nothing of its sign-in or of where
 * its version comes from; a Copilot entry with other arguments has Copilot's.
 */
export function isCustomAcpAgent(harness: string): boolean {
  return harness.startsWith("acp:") && !isCopilotAccountHarness(harness);
}

/** ACP agents that always have a row: an older host that doesn't report one shows it as such. */
export const FORK_ACP_ALWAYS_IDS: readonly string[] = Object.keys(FORK_ACP_DISPLAY_NAMES);

/**
 * Whether the host's GitHub Copilot is too old for the terminal. The web's Update can't fix it:
 * the host refuses the install, and Copilot has no update in place.
 */
export function terminalOutdated(harness: string, host: Host | null): boolean {
  return harness === "copilot-native" && harnessStatus(harness, host).reason === "version-too-low";
}

export const COPILOT_ACP_EFFORT_FAMILY = "copilot-acp";

/** The active model's advertised choices; an unreported model has no picker. */
export function forkAcpEffortLevels(
  family: string | null | undefined,
  rows: readonly NativeModelOption[],
  model: string | null,
): readonly string[] | undefined {
  if (family !== COPILOT_ACP_EFFORT_FAMILY) return undefined;
  const selected = model
    ? rows.find((row) => row.id === model || row.model === model)
    : rows.find((row) => row.isDefault);
  return selected?.supportedReasoningEfforts?.map(({ reasoningEffort }) => reasoningEffort) ?? [];
}
