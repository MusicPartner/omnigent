// Settings entries for the harness rows only a host knows: the custom ACP agents it reports.

import type { HarnessRow } from "@/lib/harnessRows";
import { harnessEntryKey, harnessPagePath, hiddenSearchWords } from "./forkHarnessMembers";
import {
  COPILOT_ACCOUNTS_ENTRIES,
  type CopilotAccountsEntry,
  HARNESS_VERSION_ENTRIES,
  type HarnessVersionEntry,
} from "./forkSettings";
import {
  HARNESS_CARD_ENTRIES,
  HARNESS_CREDENTIAL_ENTRIES,
  HARNESS_DETAIL_ENTRIES,
  type HarnessCredentialEntry,
  type HarnessDetailEntry,
  harnessName,
  NATIVE_HARNESS_IDS,
  type NativeHarnessId,
} from "./harnesses";
import type { SettingsEntry } from "./types";

/** The catalog's ACP row, whose entries a custom ACP agent's are renamed from. */
const ACP_TEMPLATE = "acp:copilot-cli" satisfies NativeHarnessId;

/**
 * The catalog harness whose entries own what *harness*'s row opens: itself, or for a custom ACP
 * agent, which the catalog can't list, the ACP row it is modelled on.
 */
export function catalogHarness(harness: string): NativeHarnessId {
  return NATIVE_HARNESS_IDS.find((id) => id === harness) ?? ACP_TEMPLATE;
}

/** The template's entry renamed for a custom ACP agent, which search doesn't list. */
function entryForRow<Entry extends SettingsEntry>(template: Entry, row: EntryRow): Entry {
  const rename = (text: string) => text.replaceAll(harnessName(ACP_TEMPLATE), row.name);
  const { description, page, parts, keywords } = template;
  const copilotOnly = hiddenSearchWords(ACP_TEMPLATE);
  return {
    ...template,
    keywords: keywords?.filter((word) => !copilotOnly.includes(word)),
    id: template.id.replace(harnessEntryKey(ACP_TEMPLATE), harnessEntryKey(row.harness)),
    label: rename(template.label),
    ...(page !== undefined && { ...harnessPagePath(row.harness), page: row.name }),
    description: rename(description),
    ...(parts && {
      parts: Object.fromEntries(Object.entries(parts).map(([part, name]) => [part, rename(name)])),
    }),
  };
}

/** The settings entries of one harness's row: its card, version and account line, its page and credential. */
export interface HarnessRowEntries {
  card: ReturnType<typeof HARNESS_CARD_ENTRIES.entry>;
  detail: HarnessDetailEntry;
  credential: HarnessCredentialEntry;
  version: HarnessVersionEntry;
  /** A Copilot harness's list of accounts. */
  accounts?: CopilotAccountsEntry;
}

type EntryRow = Pick<HarnessRow, "harness" | "name" | "description">;

/** The account list's entry, for a Copilot harness. */
function accountsOf(harness: NativeHarnessId): Pick<HarnessRowEntries, "accounts"> {
  const member = COPILOT_ACCOUNTS_ENTRIES.members.find((id) => id === harness);
  return member ? { accounts: COPILOT_ACCOUNTS_ENTRIES.entry(member) } : {};
}

// A custom row's entries stay the same objects across renders: revealing a searched row
// runs again for a new entry.
const customRowEntries = new Map<string, HarnessRowEntries>();

/** The entries a harness row renders with: the catalog's own, or a custom row's renamed ones. */
export function harnessRowEntries(row: EntryRow): HarnessRowEntries {
  const member = catalogHarness(row.harness);
  const catalog = {
    card: HARNESS_CARD_ENTRIES.entry(member),
    detail: HARNESS_DETAIL_ENTRIES.entry(member),
    credential: HARNESS_CREDENTIAL_ENTRIES.entry(member),
    version: HARNESS_VERSION_ENTRIES.entry(member),
    ...accountsOf(member),
  };
  if (member === row.harness) return catalog;
  const key = JSON.stringify([row.harness, row.name, row.description]);
  let entries = customRowEntries.get(key);
  if (!entries) {
    entries = {
      card: { ...entryForRow(catalog.card, row), description: row.description },
      detail: entryForRow(catalog.detail, row),
      credential: entryForRow(catalog.credential, row),
      version: entryForRow(catalog.version, row),
      ...(catalog.accounts && { accounts: entryForRow(catalog.accounts, row) }),
    };
    customRowEntries.set(key, entries);
  }
  return entries;
}
