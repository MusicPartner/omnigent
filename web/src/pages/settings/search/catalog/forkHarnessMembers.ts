// The fork's always-listed harness rows as members of the harness entry families, so Settings
// search finds them and their pages look their entries up as a native harness's do.

import { harnessInventoryFamily } from "@/hooks/forkHarnessInventory";
import { COPILOT_SDK_ROW, FORK_ACP_DISPLAY_NAMES } from "@/lib/forkHarnessRows";
import { NATIVE_CODING_AGENTS } from "@/lib/nativeCodingAgents";

import { type SettingsEntry, settingsEntryFamily } from "./types";

/** The harnesses the catalog builds entries for: the native registry, then the Copilot rows. */
export const CATALOG_HARNESSES = [
  ...NATIVE_CODING_AGENTS,
  { harness: "copilot", displayName: COPILOT_SDK_ROW.name },
  { harness: "acp:copilot-cli", displayName: FORK_ACP_DISPLAY_NAMES["acp:copilot-cli"] },
] as const;

/** What each Copilot harness's card and search result say. */
export const FORK_HARNESS_DESCRIPTIONS = {
  copilot: COPILOT_SDK_ROW.description,
  "acp:copilot-cli": "GitHub’s coding agent over ACP. You can change the model during a session.",
} as const;

/** The button beside a stored GitHub token that works. */
export const REPLACE_TOKEN = "Replace token";

/** Words that find a Copilot harness without being shown: the product's former name. */
export function hiddenSearchWords(harness: string): string[] {
  return harnessInventoryFamily(harness) === "copilot" ? ["Copilot CLI"] : [];
}

/**
 * A harness id as an entry id spells it: a settings hash splits on `:`, so `acp:grok` becomes
 * `acp-grok`. Native ids are unchanged.
 */
export function harnessEntryKey(harness: string): string {
  return harness.replaceAll(":", "-");
}

/**
 * The page an entry of a fork or ACP row lives on. It is given as a path: `harness` marks the
 * native harnesses, which a deployment can curate out of Settings and search.
 */
export function harnessPagePath(harness: string) {
  return { harness: undefined, path: `/settings/harnesses/${encodeURIComponent(harness)}` };
}

/**
 * A Copilot page's tab list, named for screen readers by what its tabs show, and its card's
 * gear. The harness's name comes last, so that search ranks these below its pages.
 */
function withCopilotPartsNamed<Entry extends SettingsEntry>(member: string, entry: Entry): Entry {
  const { id, label, parts } = entry;
  if (harnessInventoryFamily(member) !== "copilot") return entry;
  if (id === `harness-${member}` && parts?.settings !== undefined) {
    return { ...entry, parts: { ...parts, settings: `Settings page of ${label}` } };
  }
  if (id === `harness-${member}-detail` && parts?.tab !== undefined) {
    return { ...entry, parts: { ...parts, tab: `MCP servers, skills and plugins of ${label}` } };
  }
  if (id === `harness-${member}-credential`) {
    const { credentialAction } = entry.nameAlternatives ?? {};
    return {
      ...entry,
      nameAlternatives: {
        ...entry.nameAlternatives,
        credentialAction: { ...credentialAction, replaceToken: REPLACE_TOKEN },
      },
    };
  }
  return entry;
}

/** `settingsEntryFamily` for families of harnesses, whose members include the Copilot rows. */
export function harnessEntryFamily<const Member extends string, const Entry extends SettingsEntry>(
  spec: Parameters<typeof settingsEntryFamily<Member, Entry>>[0],
) {
  return settingsEntryFamily<Member, Entry>({
    ...spec,
    build: (member) => {
      const built = withCopilotPartsNamed(member, spec.build(member));
      const entry = {
        ...built,
        keywords: [...(built.keywords ?? []), ...hiddenSearchWords(member)],
      };
      if (NATIVE_CODING_AGENTS.some((agent) => agent.harness === member)) return entry;
      const { harness, id, revealedBy } = entry;
      return {
        ...entry,
        id: harnessEntryKey(id),
        ...(harness !== undefined && harnessPagePath(harness)),
        ...(revealedBy !== undefined && {
          revealedBy:
            typeof revealedBy === "string"
              ? harnessEntryKey(revealedBy)
              : { ...revealedBy, entry: harnessEntryKey(revealedBy.entry) },
        }),
      };
    },
  });
}
