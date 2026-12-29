/** Harness rows for the Settings Harnesses page: the ACP agents an online host reports. */
import type { Host } from "@/hooks/useHosts";
import { isAcpHarnessAgent } from "@/lib/agentGrouping";
import { BRAIN_HARNESS_LABELS, capitalizeAgentName } from "@/lib/agentLabels";
import { harnessFamily } from "@/lib/forkHarness";
import { FORK_HARNESS_NAMES, mixedListLabel } from "@/lib/forkHarnessNames";
import { nativeCodingAgentForHarness } from "@/lib/nativeCodingAgents";

const ACP_PREFIX = "acp:";
// What the server accepts as an ACP agent name (see `advertised_acp_slugs`).
const SLUG_PATTERN = /^[a-z0-9]+(?:--?[a-z0-9]+)*$/;
const MAX_SLUG_LENGTH = 48;

export const ACP_AGENT_DESCRIPTION = "An agent that runs over the Agent Client Protocol (ACP).";

/** Built-in ACP agents; the rule is in `omnigent/acp_builtin_agents.py`. */
const BUILTIN_ACP_HARNESSES = ["acp:copilot-cli"] as const;

/**
 * The built-in agent an ACP id is, or is a variant of (`acp:copilot-cli--<name>`: the same
 * program, set up differently). Any other id is returned as it is.
 */
export function builtinHarness(harness: string): string {
  return (
    BUILTIN_ACP_HARNESSES.find((id) => harness === id || harness.startsWith(`${id}--`)) ?? harness
  );
}

/** One harness row: its readiness key on a host, and the text its card and page show. */
export interface HarnessRow {
  /** The readiness and install key, such as `claude-native`, `grok` or `acp:<slug>`. */
  harness: string;
  name: string;
  description: string;
  /** Icon key: the agent name the composer's icon map knows the row by. */
  agentName: string;
  /** `native` for a built-in CLI, `sdk` for an SDK harness, `acp` for an ACP agent. */
  kind: "native" | "sdk" | "acp";
}

/**
 * How the agent behind a harness id runs: in a terminal (`native`), without one (`sdk`) or over
 * ACP. `labels` and `acpHarnesses` are what `/v1/harnesses` declares; `undefined` for an id
 * neither the id itself nor they tell about.
 */
export function harnessKind(
  harness: string,
  {
    labels = BRAIN_HARNESS_LABELS,
    acpHarnesses,
  }: { labels?: Readonly<Record<string, string>>; acpHarnesses?: ReadonlySet<string> } = {},
): HarnessRow["kind"] | undefined {
  // ACP first: an agent a person named "... Native" is `acp:...-native`.
  if (harness === "acp" || acpHarnesses?.has(harness) || isAcpHarnessAgent({ harness }))
    return "acp";
  if (/^native-|-native$/.test(harness)) return "native";
  if (Object.hasOwn(labels, harness) || harnessFamily(harness)) return "sdk";
  return undefined;
}

/** The valid ACP slugs among a host's readiness keys, sorted. Invalid keys are ignored. */
export function advertisedAcpSlugs(host: Pick<Host, "configured_harnesses">): string[] {
  const slugs = new Set<string>();
  for (const key of Object.keys(host.configured_harnesses ?? {})) {
    if (!key.startsWith(ACP_PREFIX)) continue;
    const slug = key.slice(ACP_PREFIX.length);
    if (slug.length <= MAX_SLUG_LENGTH && SLUG_PATTERN.test(slug)) slugs.add(slug);
  }
  return [...slugs].sort();
}

/**
 * The ACP rows to list: each builtin ACP CLI id the server declares, then each `acp:<slug>` any
 * online host reports. Offline hosts add none. `labels` gives builtin rows their catalog label;
 * `displayNames` overrides a row's name by its harness id; `alwaysIds` lists agents that always
 * have a row, so a host that predates them shows them as not reported.
 */
export function buildAcpHarnessRows({
  hosts,
  builtinIds,
  labels,
  displayNames = {},
  alwaysIds = [],
}: {
  hosts: readonly Host[];
  builtinIds: ReadonlySet<string>;
  labels: Readonly<Record<string, string>>;
  displayNames?: Readonly<Record<string, string>>;
  alwaysIds?: readonly string[];
}): HarnessRow[] {
  const harnesses = new Set<string>([
    ...[...builtinIds].filter((id) => !id.startsWith(ACP_PREFIX)),
    ...alwaysIds,
  ]);
  for (const host of hosts) {
    if (host.status !== "online") continue;
    for (const slug of advertisedAcpSlugs(host)) harnesses.add(`${ACP_PREFIX}${slug}`);
  }
  return [...harnesses].sort().map((harness) => ({
    harness,
    name:
      displayNames[harness] ??
      labels[harness] ??
      capitalizeAgentName(harness.replace(ACP_PREFIX, "")),
    description: ACP_AGENT_DESCRIPTION,
    agentName: harness,
    kind: "acp" as const,
  }));
}

/**
 * Whether the host's readiness report includes *harness*. A host that omits it (an older host,
 * or one that does not offer the agent) has no status to show for the row.
 */
export function hostReportsHarness(harness: string, host: Host | null): boolean {
  return !!host?.configured_harnesses && harness in host.configured_harnesses;
}

/**
 * Whether *row*'s status cannot be shown on *host*: a non-native row the host does not report.
 * Native rows keep their existing neutral status, so an older host shows no false warning.
 */
export function rowUnreported(
  row: Pick<HarnessRow, "harness" | "kind">,
  host: Host | null,
): boolean {
  return row.kind !== "native" && host !== null && !hostReportsHarness(row.harness, host);
}

/**
 * A custom agent's harness by name. `/v1/harnesses` (`labels`) names no terminal harness,
 * nor an ACP agent only a host knows.
 */
export function agentHarnessName(
  harness: string,
  labels: Readonly<Record<string, string>>,
): string {
  const forkNames: Readonly<Record<string, string>> = FORK_HARNESS_NAMES;
  return (
    nativeCodingAgentForHarness(harness)?.displayName ??
    mixedListLabel(harness, labels) ??
    forkNames[harness] ??
    (harness.startsWith(ACP_PREFIX)
      ? capitalizeAgentName(harness.slice(ACP_PREFIX.length))
      : harness)
  );
}
