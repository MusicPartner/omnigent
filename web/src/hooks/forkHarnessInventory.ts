// The Copilot family's place in the host inventory. The Copilot SDK and the Copilot CLI read
// one `~/.copilot`, so both of their ids belong to the `copilot` family.

import type { InventoryHarness } from "./useHarnessInventory";

/** Every harness id whose page shows a family's inventory. */
export const INVENTORY_PAGE_HARNESS_IDS: Record<InventoryHarness, readonly string[]> = {
  claude: ["claude-native"],
  codex: ["codex-native"],
  cursor: ["cursor-native"],
  pi: ["pi-native"],
  copilot: ["copilot", "acp:copilot-cli"],
};

/** The families whose plugins come from the plugins endpoint, which carries their metadata. */
export const PLUGIN_METADATA_FAMILIES: readonly InventoryHarness[] = ["claude", "copilot"];

/** The first readiness among a family's ids that says the harness is installed. */
export function familyReadiness(
  configured: Record<string, boolean | string>,
  family: InventoryHarness,
): boolean | string | undefined {
  return INVENTORY_PAGE_HARNESS_IDS[family]
    .map((id) => configured[id])
    .find((readiness) => readiness !== undefined && readiness !== "binary-missing");
}

/**
 * The plugins request's query, naming the metadata families read. The host lists Claude's alone
 * when none is named, so an older server never receives Copilot rows it cannot validate.
 */
export function pluginFamiliesQuery(families: readonly InventoryHarness[]): string {
  const query = families
    .filter((family) => PLUGIN_METADATA_FAMILIES.includes(family))
    .map((family) => `families=${encodeURIComponent(family)}`)
    .join("&");
  return query ? `?${query}` : "";
}
