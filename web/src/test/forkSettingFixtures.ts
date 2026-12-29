// Setting and harness report rows shared by the fork's tests.

import type { CentralSetting } from "@/lib/forkCentralSettings";
import type { HarnessReportRow } from "@/lib/harnessReport";

/** An on/off central setting that no host has been counted for. */
export function boolSetting(
  overrides: Partial<Extract<CentralSetting, { value_type: "bool" }>> = {},
) {
  return {
    name: "outbound_privacy",
    title: "Outbound privacy",
    description: "Turn off telemetry and update checks.",
    value_type: "bool",
    modes: ["host_decides", "enforced"],
    mode: "host_decides",
    value: false,
    allowed_values: null,
    pinned: false,
    pinned_source: null,
    pinned_key: null,
    applies: "now",
    stricter_locally: true,
    host_summary: { total: 0, applies: 0, unsupported: 0, exceptions: [], exceptions_total: 0 },
    ...overrides,
  } as CentralSetting;
}

/** An installed Codex whose latest version was never checked. */
export function harnessReportRow(overrides: Partial<HarnessReportRow> = {}): HarnessReportRow {
  return {
    harness: "codex",
    display: "Codex",
    installed_version: "2.1.349",
    minimum_version: "2.1.161",
    latest_version: null,
    latest_source: "npm",
    latest_error: null,
    latest_checked_at: null,
    status: "ok",
    can_update: false,
    ...overrides,
  };
}
