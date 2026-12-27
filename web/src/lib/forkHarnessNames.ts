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

/** Names that replace a `/v1/harnesses` label, whose lists show text only. */
export const FORK_HARNESS_LABELS: Readonly<Record<string, string>> = {
  copilot: harnessTextName("copilot"),
};
