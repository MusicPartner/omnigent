import { COPILOT_SDK_ROW, FORK_ACP_DISPLAY_NAMES } from "@/lib/forkHarnessRows";
import {
  HARNESS_CARD_ENTRIES,
  HARNESS_CREDENTIAL_ENTRIES,
  HARNESS_DETAIL_ENTRIES,
  HARNESS_PLUGIN_ENTRIES,
  type HarnessCredentialEntry,
  type HarnessDetailEntry,
  harnessInventoryPage,
  harnessName,
  type InventoryPageEntries,
  isInventoryPageHarness,
  MCP_SERVER_LIST_ENTRIES,
  type McpServerListEntry,
  NATIVE_HARNESS_IDS,
  type NativeHarnessId,
} from "./harnesses";
import type { SettingsEntry } from "./types";

/**
 * A harness's entry key: its id with `:` replaced, since a settings hash splits on `:`. Native ids
 * are unchanged, and `acp:grok` becomes `acp-grok`.
 */
export function harnessEntryKey(harness: string): string {
  return harness.replaceAll(":", "-");
}

/** The Copilot harnesses, which read one configuration; the fork names their pages. */
const FORK_PAGE_HARNESSES = ["copilot", "acp:copilot-cli"] as const;
type ForkPageHarnessId = (typeof FORK_PAGE_HARNESSES)[number];

const FORK_PAGE_NAMES: Readonly<Record<ForkPageHarnessId, string>> = {
  copilot: COPILOT_SDK_ROW.name,
  "acp:copilot-cli": FORK_ACP_DISPLAY_NAMES["acp:copilot-cli"],
};

function isForkPageHarness(harness: string): harness is ForkPageHarnessId {
  return (FORK_PAGE_HARNESSES as readonly string[]).includes(harness);
}

/** Whether an MCP list entry has its per-server switch part. */
export function hasMcpServerSwitch(entry: SettingsEntry): entry is McpServerListEntry {
  return entry.parts?.enabled !== undefined;
}

const nativeId = (harness: string): NativeHarnessId | undefined =>
  NATIVE_HARNESS_IDS.find((id) => id === harness);

/**
 * A native harness's entry renamed for a row the catalog has no family member for. Such a row's
 * page isn't listed in search, so it needs no family of its own.
 */
function entryForRow<Entry extends SettingsEntry>(
  template: Entry,
  templateHarness: NativeHarnessId,
  row: { harness: string; name: string },
): Entry {
  const rename = (text: string) => text.replaceAll(harnessName(templateHarness), row.name);
  const rekey = (id: string) => id.replace(templateHarness, harnessEntryKey(row.harness));
  const { description, harness, parts, revealedBy } = template;
  return {
    ...template,
    id: rekey(template.id),
    label: rename(template.label),
    ...(harness !== undefined && { harness: row.harness, page: row.name }),
    ...(description !== undefined && { description: rename(description) }),
    ...(parts && {
      parts: Object.fromEntries(Object.entries(parts).map(([part, name]) => [part, rename(name)])),
    }),
    ...(typeof revealedBy === "object" && {
      revealedBy: { ...revealedBy, entry: rekey(revealedBy.entry) },
    }),
  };
}

/** The settings entries of one harness's row: its card, its page and its Credential card. */
export interface HarnessRowEntries {
  card: ReturnType<typeof HARNESS_CARD_ENTRIES.entry>;
  detail: HarnessDetailEntry;
  credential: HarnessCredentialEntry & {
    readonly nameAlternatives: {
      readonly credentialAction: { readonly signInSteps?: string };
    };
  };
}

// A fork row's entries stay the same objects across renders: revealing a searched row
// runs again for a new entry.
const forkRowEntries = new Map<string, HarnessRowEntries>();

/** The entries a harness row renders with: a native row's own, or the fork row's renamed ones. */
export function harnessRowEntries(row: {
  harness: string;
  name: string;
  description: string;
}): HarnessRowEntries {
  const native = nativeId(row.harness);
  if (native) {
    return {
      card: HARNESS_CARD_ENTRIES.entry(native),
      detail: HARNESS_DETAIL_ENTRIES.entry(native),
      credential: HARNESS_CREDENTIAL_ENTRIES.entry(native),
    };
  }
  const key = JSON.stringify([row.harness, row.name, row.description]);
  let entries = forkRowEntries.get(key);
  if (!entries) forkRowEntries.set(key, (entries = renamedRowEntries(row)));
  return entries;
}

function renamedRowEntries(row: {
  harness: string;
  name: string;
  description: string;
}): HarnessRowEntries {
  // The template's page lists an inventory exactly when the row's does.
  const template = isForkPageHarness(row.harness)
    ? "claude-native"
    : NATIVE_HARNESS_IDS.find((id) => !isInventoryPageHarness(id))!;
  const credential = entryForRow(HARNESS_CREDENTIAL_ENTRIES.entry(template), template, row);
  return {
    card: {
      ...entryForRow(HARNESS_CARD_ENTRIES.entry(template), template, row),
      description: row.description,
    },
    detail: entryForRow(HARNESS_DETAIL_ENTRIES.entry(template), template, row),
    credential: {
      ...credential,
      nameAlternatives: {
        ...credential.nameAlternatives,
        credentialAction: {
          ...credential.nameAlternatives.credentialAction,
          // A Copilot or ACP row whose host has no sign-in flow shows the steps instead.
          signInSteps: "Show sign-in steps",
        },
      },
    },
  };
}

/** `harnessInventoryPage` for any row; `detail` is the entry of the page that lists it. */
export function rowInventoryPage(
  harness: string,
  detail: HarnessDetailEntry,
): InventoryPageEntries | undefined {
  if (!isForkPageHarness(harness)) {
    const native = nativeId(harness);
    return native && harnessInventoryPage(native);
  }
  const row = { harness, name: FORK_PAGE_NAMES[harness] };
  // A list without a switch: the Copilot rows are read-only.
  const template = "cursor-native";
  return {
    family: "copilot",
    harness,
    detail,
    plugin: entryForRow(HARNESS_PLUGIN_ENTRIES.entry(template), template, row),
    mcp: entryForRow(MCP_SERVER_LIST_ENTRIES.entry(template), template, row),
  };
}
