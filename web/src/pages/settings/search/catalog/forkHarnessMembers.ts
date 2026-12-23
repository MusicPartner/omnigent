// The fork's always-listed harness rows as members of the harness entry families, so Settings
// search finds them and their pages look their entries up as a native harness's do.

import { COPILOT_SDK_ROW, FORK_ACP_DISPLAY_NAMES } from "@/lib/forkHarnessRows";
import { NATIVE_CODING_AGENTS } from "@/lib/nativeCodingAgents";

import { type SettingsEntry, settingsEntryFamily } from "./types";

/** The harnesses the catalog builds entries for: the native registry, then the Copilot rows. */
export const CATALOG_HARNESSES = [
  ...NATIVE_CODING_AGENTS,
  { harness: "copilot", displayName: COPILOT_SDK_ROW.name },
  { harness: "acp:copilot-cli", displayName: FORK_ACP_DISPLAY_NAMES["acp:copilot-cli"] },
] as const;

/** The Copilot harnesses' search descriptions; the CLI's card shows none. */
export const FORK_HARNESS_DESCRIPTIONS = {
  copilot: COPILOT_SDK_ROW.description,
  "acp:copilot-cli": "GitHub’s coding agent, run through its own command-line tool.",
} as const;

/**
 * A harness id as an entry id spells it: a settings hash splits on `:`, so `acp:grok` becomes
 * `acp-grok`. Native ids are unchanged.
 */
export function harnessEntryKey(harness: string): string {
  return harness.replaceAll(":", "-");
}

/** An ACP row's Credential button: its host has no sign-in flow, so it shows the steps. */
export const ACP_CREDENTIAL_ACTION = "Show sign-in steps";

/** `settingsEntryFamily` for families of harnesses, whose members include ACP ids. */
export function harnessEntryFamily<const Member extends string, const Entry extends SettingsEntry>(
  spec: Parameters<typeof settingsEntryFamily<Member, Entry>>[0],
) {
  return settingsEntryFamily<Member, Entry>({
    ...spec,
    build: (member) => {
      const entry = spec.build(member);
      if (!member.startsWith("acp:")) return entry;
      const { id, parts, revealedBy } = entry;
      return {
        ...entry,
        id: harnessEntryKey(id),
        ...(parts?.credentialAction !== undefined && {
          parts: { ...parts, credentialAction: ACP_CREDENTIAL_ACTION },
        }),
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
