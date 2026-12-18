import { COPILOT_SDK_ROW, FORK_ACP_DISPLAY_NAMES } from "@/lib/forkHarnessRows";
import type { SettingsEntry } from "./types";
import type { McpServerListEntry } from "./harnesses";
/**
 * A harness's entry key: its id with `:` replaced, since a settings hash splits on `:`. Native ids
 * are unchanged, and `acp:grok` becomes `acp-grok`.
 */
export function harnessEntryKey(harness: string): string {
  return harness.replaceAll(":", "-");
}
/** The Copilot harnesses, which read one configuration; the fork names their pages. */
export const FORK_PAGE_HARNESSES = ["copilot", "acp:copilot-cli"] as const;
type ForkPageHarnessId = (typeof FORK_PAGE_HARNESSES)[number];

export const FORK_PAGE_NAMES: Readonly<Record<ForkPageHarnessId, string>> = {
  copilot: COPILOT_SDK_ROW.name,
  "acp:copilot-cli": FORK_ACP_DISPLAY_NAMES["acp:copilot-cli"],
};

export function isForkPageHarness(harness: string): harness is ForkPageHarnessId {
  return (FORK_PAGE_HARNESSES as readonly string[]).includes(harness);
}
/** Whether an MCP list entry has its per-server switch part. */
export function hasMcpServerSwitch(entry: SettingsEntry): entry is McpServerListEntry {
  return entry.parts?.enabled !== undefined;
}
