// The Copilot family's place in the host inventory. The Copilot SDK and the Copilot CLI, in
// the terminal or over ACP, read one `~/.copilot`, so their ids belong to the `copilot` family.

import { builtinHarness } from "@/lib/harnessRows";
import type { InventoryHarness } from "./useHarnessInventory";

/** Every harness id whose page shows a family's inventory. */
const INVENTORY_PAGE_HARNESS_IDS: Record<InventoryHarness, readonly string[]> = {
  claude: ["claude-native"],
  codex: ["codex-native"],
  cursor: ["cursor-native"],
  pi: ["pi-native"],
  copilot: ["copilot", "acp:copilot-cli", "copilot-native"],
};

/** The family whose inventory a harness's page shows; undefined for a harness without one. */
export function harnessInventoryFamily(harness: string): InventoryHarness | undefined {
  const families = Object.keys(INVENTORY_PAGE_HARNESS_IDS) as InventoryHarness[];
  const id = builtinHarness(harness);
  return families.find((family) => INVENTORY_PAGE_HARNESS_IDS[family].includes(id));
}

/** Whether a family's plugins come from the plugins endpoint, which carries their metadata. */
export function hasPluginMetadata(family: InventoryHarness): boolean {
  return family === "claude" || family === "copilot";
}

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
 * The queries that ask a host for some families' MCP servers and plugins. A host lists neither
 * for Copilot unless it is named, so an older server never receives Copilot rows it cannot
 * validate. `mcpKey` keeps a Copilot read apart from the shared one in the query cache.
 */
export function inventoryQueries(families: readonly InventoryHarness[]) {
  const mcps = families.includes("copilot") ? "?families=copilot" : "";
  const plugins = families
    .filter(hasPluginMetadata)
    .map((family) => `families=${encodeURIComponent(family)}`)
    .join("&");
  return { mcps, mcpKey: mcps ? [mcps] : [], plugins: plugins && `?${plugins}` };
}
