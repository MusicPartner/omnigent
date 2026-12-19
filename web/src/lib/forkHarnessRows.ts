/**
 * Fork rows for the Settings Harnesses page. The page reads them through its generic row seam:
 * the Copilot SDK joins the grid, and the Copilot CLI keeps its display name among the ACP agents.
 */
import type { HarnessRow } from "@/lib/harnessRows";

/** The Copilot SDK harness, a row of the main grid. */
export const COPILOT_SDK_ROW: HarnessRow = {
  harness: "copilot",
  name: "GitHub Copilot SDK",
  description: "GitHub’s coding agent, run through the Copilot SDK.",
  agentName: "copilot",
  kind: "sdk",
};

/** Fork rows added to the main grid after the native CLIs. */
export const FORK_GRID_ROWS: readonly HarnessRow[] = [COPILOT_SDK_ROW];

/** Display names of ACP agents the fork knows, by harness id; other agents are title-cased. */
export const FORK_ACP_DISPLAY_NAMES: Readonly<Record<string, string>> = {
  "acp:copilot-cli": "GitHub Copilot CLI",
};

/** ACP agents that always have a row: an older host that doesn't report one shows it as such. */
export const FORK_ACP_ALWAYS_IDS: readonly string[] = Object.keys(FORK_ACP_DISPLAY_NAMES);

/** Effort ladders keyed by the ACP families advertised by the server. */
export const FORK_ACP_EFFORT_LEVELS: Readonly<Record<string, readonly string[]>> = {
  "copilot-acp": ["none", "low", "medium", "high", "xhigh", "max"],
};
