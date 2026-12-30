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

/**
 * The family whose servers `/mcp` lists for a Copilot chat without a terminal, once its host is
 * known: the SDK and the ACP agent load the person's own servers, like the terminal.
 */
export function copilotHostMcpKey(harness: string | null, hostId: string | null) {
  const copilot = harness !== null && harnessInventoryFamily(harness) === "copilot";
  return copilot && hostId !== null ? "copilot" : undefined;
}

/** The families whose installed plugins a host lists; the others' are read off their rows. */
export function listsPlugins(family: InventoryHarness): boolean {
  return family === "claude" || family === "copilot";
}

/**
 * A host from before Copilot's plugin list gives the Copilot page a Plugins tab only when its
 * rows name a plugin.
 */
export function shownKinds<Kind extends { id: string }>(
  kinds: readonly Kind[],
  family: InventoryHarness,
  pluginCount: number,
  pluginsUnsupported = false,
): readonly Kind[] {
  const hidden = family === "copilot" && pluginsUnsupported && pluginCount === 0;
  return hidden ? kinds.filter((kind) => kind.id !== "plugins") : kinds;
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
 * The query that asks a host for some families' MCP servers and plugins. A host lists none for
 * Copilot unless it is named, so an older server never receives Copilot rows it cannot validate.
 * `key` keeps a Copilot read apart from the shared one in the query cache, and `plugins` is the
 * family whose rows the plugin list then holds.
 */
export function inventoryQueries(families: readonly InventoryHarness[]) {
  const copilot = families.includes("copilot");
  const search = copilot ? "?families=copilot" : "";
  const plugins: InventoryHarness = copilot ? "copilot" : "claude";
  return { search, key: search ? [search] : [], plugins };
}
