import { useMemo } from "react";

import type { Host } from "@/hooks/useHosts";
import { harnessUnavailableReasonOnHost } from "@/lib/harnessSetup";

/** Whether *host* says that its system can't run *harness* (omnigent/native/windows_harness_gate.py). */
export function unavailableOnHost(
  harness: string | null | undefined,
  host: Host | null | undefined,
): boolean {
  return !!harness && `unavailable:${harness}` in (host?.configured_harnesses ?? {});
}

/**
 * *preferred* and the entries that New Chat may start in its place: of the same kind, so never
 * an ACP agent for a terminal, and ready. One that the host doesn't report is not.
 */
export function useReplacements<Entry extends { harness?: string | null }>(
  entries: readonly Entry[],
  preferred: string | null | undefined,
  host: Host | null | undefined,
): Entry[] {
  return useMemo(() => {
    const isAcp = (harness: string | null | undefined) => harness?.startsWith("acp:") ?? false;
    return entries.filter(
      ({ harness }) =>
        harness === preferred ||
        (isAcp(harness) === isAcp(preferred) &&
          harnessUnavailableReasonOnHost(harness, host) === null),
    );
  }, [entries, preferred, host]);
}
