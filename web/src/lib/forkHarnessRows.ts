/**
 * Fork feature (upstream candidate): Settings → Harnesses rows for the Copilot SDK harness and
 * the `acp:<slug>` agents hosts report. They have no native CLI, so they are not in
 * `NATIVE_CODING_AGENTS`; their readiness is the host's `configured_harnesses` entry
 * (`copilot`, `acp:<slug>`), the same source the agent picker reads.
 */
import type { Host } from "@/hooks/useHosts";
import { capitalizeAgentName } from "@/lib/agentLabels";
import { harnessStatus } from "@/lib/harnessFix";

const ACP_PREFIX = "acp:";
// What the server accepts as an ACP agent name (see `advertised_acp_slugs`).
const SLUG_PATTERN = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
const MAX_SLUG_LENGTH = 48;

export const COPILOT_HARNESS = "copilot";

// Names the picker shows for ACP agents the app knows; other slugs are title-cased.
const KNOWN_ACP_NAMES: Readonly<Record<string, string>> = {
  "copilot-cli": "GitHub Copilot CLI",
};

export interface ForkHarnessRow {
  /** Readiness key on the host, e.g. `copilot` or `acp:copilot-cli`. */
  harness: string;
  name: string;
  description: string;
  kind: "sdk" | "acp";
}

/** Readiness of one row on the selected host, with the text the card shows for it. */
export interface ForkHarnessStatus {
  ready: boolean;
  /** The host reports nothing for this row (older host, or it does not offer the agent). */
  unknown: boolean;
  /** Readiness reason such as `needs-auth`; null when ready or unknown. */
  reason: string | null;
  /** One line of what to do on the host; null when there is nothing to do. */
  hint: string | null;
}

/** Display name for an ACP slug, e.g. `copilot-cli` → "GitHub Copilot CLI", `kilo-code` → "Kilo-code". */
export function acpAgentName(slug: string): string {
  return KNOWN_ACP_NAMES[slug] ?? capitalizeAgentName(slug);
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
 * Rows to list: Copilot first, then each ACP agent any online host reports.
 *
 * @param hosts - Hosts the user can see; offline hosts add no rows.
 */
export function buildForkHarnessRows(hosts: readonly Host[]): ForkHarnessRow[] {
  const slugs = new Set<string>();
  for (const host of hosts) {
    if (host.status === "online") advertisedAcpSlugs(host).forEach((slug) => slugs.add(slug));
  }
  return [
    {
      harness: COPILOT_HARNESS,
      name: "GitHub Copilot",
      description: "GitHub’s coding agent, run through the Copilot SDK.",
      kind: "sdk",
    },
    ...[...slugs].sort().map((slug) => ({
      harness: `${ACP_PREFIX}${slug}`,
      name: acpAgentName(slug),
      description: "An agent that runs over the Agent Client Protocol (ACP).",
      kind: "acp" as const,
    })),
  ];
}

function hintFor(row: ForkHarnessRow, reason: string | null, hostName: string): string | null {
  const who = row.kind === "sdk" ? "Copilot" : row.name;
  switch (reason) {
    case "needs-auth":
      return row.kind === "sdk"
        ? `Run \`copilot login\` on ${hostName}, or set a GitHub token there.`
        : `Sign in to ${who} on ${hostName}, using the agent’s own login.`;
    case "binary-missing":
      return `Install ${who} on ${hostName}.`;
    case "version-too-low":
      return `Update ${who} on ${hostName}.`;
    case "unconfigured":
      return `Set up ${who} on ${hostName}.`;
    case "readiness-error":
      return `${who} isn’t working on ${hostName}.`;
    case "cli-unresponsive":
      return `${who} on ${hostName} did not answer a version check.`;
    default:
      return null;
  }
}

/** Status and hint of *row* on *host*, from the host's own readiness report. */
export function forkHarnessStatus(row: ForkHarnessRow, host: Host | null): ForkHarnessStatus {
  const reported = !!host?.configured_harnesses && row.harness in host.configured_harnesses;
  if (!host || !reported) return { ready: false, unknown: true, reason: null, hint: null };
  const status = harnessStatus(row.harness, host);
  return {
    ready: status.ready,
    unknown: false,
    reason: status.reason,
    hint: status.ready ? null : hintFor(row, status.reason, host.name),
  };
}
