/** Fork feature: the names of the harnesses the fork names itself, by harness id. */

/** Both GitHub Copilot entries share a name; the kind mark on the icon tells them apart. */
export const FORK_HARNESS_NAMES = {
  "copilot-native": "GitHub Copilot",
  copilot: "GitHub Copilot",
  "acp:copilot-cli": "Copilot ACP",
} as const;

/** The name for a place that shows only text, where the shared name would read twice. */
export function harnessTextName(harness: keyof typeof FORK_HARNESS_NAMES): string {
  const name = FORK_HARNESS_NAMES[harness];
  return harness === "copilot" ? `${name} (SDK)` : name;
}

/** The text name of a harness, if the fork names it. */
export function forkTextName(harness: string): string | undefined {
  return Object.hasOwn(FORK_HARNESS_NAMES, harness)
    ? harnessTextName(harness as keyof typeof FORK_HARNESS_NAMES)
    : undefined;
}

/** The built-in ACP agent's id, and the one a host on older code derived from its name. */
const ACP_IDS: readonly string[] = ["acp:copilot-cli", "acp:copilot-acp"];
/** Its name as earlier setups and people wrote it, e.g. "CoPilot-ACP" or "Copilot CLI". */
const ACP_SPELLINGS = /^\s*(github[\s_-]*)?copilot[\s_-]*(acp|cli)\s*$/i;

/**
 * The name for a `/v1/harnesses` label. The catalog lists no terminal, so Copilot needs no
 * "(SDK)" there. A person's own name for their Copilot ACP entry stays.
 */
export function forkHarnessLabel(harness: string, label: string): string {
  if (harness === "copilot") return FORK_HARNESS_NAMES.copilot;
  const builtIn = ACP_IDS.includes(harness) && ACP_SPELLINGS.test(label);
  return builtIn ? FORK_HARNESS_NAMES["acp:copilot-cli"] : label;
}

/** The Copilot ACP agent's name for its id; every other agent name is returned as it is. */
export function forkAgentName(name: string): string {
  // `copilot-acp` is the id a host on older code derived from the entry's name.
  if (/^copilot-(cli|acp)$/.test(name)) return FORK_HARNESS_NAMES["acp:copilot-cli"];
  // An entry set up differently is shown by its own name, never as the built-in.
  return name.replace(/^copilot-(cli|acp)--/, "");
}

/** A harness's name in a text-only list that can hold the terminal version as well. */
export function mixedListLabel(
  harness: string,
  labels: Readonly<Record<string, string>>,
): string | undefined {
  return harness === "copilot" ? harnessTextName("copilot") : labels[harness];
}
