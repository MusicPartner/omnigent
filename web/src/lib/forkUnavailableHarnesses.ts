/** The harnesses that a Windows host can't run: every screen shows them, with the reason. */
import type { Host } from "@/hooks/useHosts";
import { nativeCodingAgentForHarness } from "@/lib/nativeCodingAgents";

export const NOT_SUPPORTED_TEXT = "Not supported on Windows";

/** Whether *host* says that its system can't run *harness* (omnigent/native/windows_harness_gate.py). */
export function unavailableOnHost(
  harness: string | null | undefined,
  host: Host | null | undefined,
): boolean {
  return !!harness && `unavailable:${harness}` in (host?.configured_harnesses ?? {});
}

/** The words of the host's refused start, for a *harness* that is {@link unavailableOnHost}. */
export function notSupportedSentence(harness: string, host: Host | null | undefined): string {
  const base = harness.replace(/-native$/, "");
  const name = nativeCodingAgentForHarness(`${base}-native`)?.displayName ?? base;
  const subject = unavailableOnHost(base, host) ? name : `The ${name} terminal`;
  return `${subject} is not available on Windows yet. Choose another agent.`;
}
