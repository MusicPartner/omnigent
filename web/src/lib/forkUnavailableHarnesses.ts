import type { Host } from "@/hooks/useHosts";

/** Whether *host* says that its system can't run *harness* (omnigent/native/windows_harness_gate.py). */
export function unavailableOnHost(
  harness: string | null | undefined,
  host: Host | null | undefined,
): boolean {
  return !!harness && `unavailable:${harness}` in (host?.configured_harnesses ?? {});
}
