// The hosts that cannot install the Copilot CLI: the server's install list is the same for
// every host, so only the host's readiness map tells.

import type { Host } from "@/hooks/useHosts";

const CLI = "acp:copilot-cli";
/** Added by a host that reports the agent but cannot install it (fork_copilot_install.py). */
const BY_HAND = "install-by-hand:copilot-cli";
const HARNESSES = new Set([CLI, "copilot-native", "native-copilot", "github-copilot-native"]);

/** Whether the program of *harness* is installed and updated by hand on *host*. */
export function installsByHand(
  harness: string | null | undefined,
  host: Host | null | undefined,
): boolean {
  const readiness = host?.configured_harnesses;
  if (!harness || !HARNESSES.has(harness) || !readiness) return false;
  // Every host that can install the agent lists it. One that names neither Copilot says nothing.
  return BY_HAND in readiness || ("copilot-native" in readiness && !(CLI in readiness));
}

/** The line saying what to do about a missing or outdated program there, else null. */
export function byHandLine(
  harness: string | null | undefined,
  host: Host | null | undefined,
): string | null {
  if (!host || !installsByHand(harness, host)) return null;
  const state = host.configured_harnesses?.[harness as string];
  const outdated = state === "version-too-low";
  // `false` is an installed program whose agent is not set up: Set up stays.
  if (!outdated && state !== undefined && state !== "binary-missing") return null;
  const verb = outdated ? "Update" : "Install";
  return `${verb} GitHub Copilot on ${host.name} from github.com/github/copilot-cli`;
}
