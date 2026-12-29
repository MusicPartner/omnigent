import { describe, expect, it } from "vitest";

import type { Host } from "@/hooks/useHosts";
import { buildAcpHarnessRows, rowUnreported } from "@/lib/harnessRows";
import { nativeCodingAgentForHarness } from "@/lib/nativeCodingAgents";

import {
  COPILOT_SDK_ROW,
  FORK_ACP_ALWAYS_IDS,
  FORK_ACP_DISPLAY_NAMES,
  FORK_GRID_ROWS,
} from "./forkHarnessRows";

describe("fork grid rows", () => {
  it("adds the headless GitHub Copilot as an SDK row on the main grid", () => {
    expect(FORK_GRID_ROWS).toEqual([COPILOT_SDK_ROW]);
    expect(COPILOT_SDK_ROW).toMatchObject({
      harness: "copilot",
      kind: "sdk",
      name: "GitHub Copilot (SDK)",
    });
  });
});

describe("fork ACP display names", () => {
  it("names the Copilot CLI in the ACP section, whatever the host reports", () => {
    const host: Host = {
      host_id: "h1",
      name: "Workstation",
      owner: "u",
      status: "online",
      configured_harnesses: { "acp:copilot-cli": true },
    };
    const rows = buildAcpHarnessRows({
      hosts: [host],
      builtinIds: new Set(),
      labels: {},
      displayNames: FORK_ACP_DISPLAY_NAMES,
    });
    expect(rows.map((row) => [row.harness, row.name])).toEqual([
      ["acp:copilot-cli", "Copilot ACP"],
    ]);
  });

  it("lists the Copilot CLI for a host that predates it, to show it as not reported", () => {
    const olderHost: Host = {
      host_id: "h1",
      name: "Workstation",
      owner: "u",
      status: "online",
      configured_harnesses: {},
    };
    const rows = buildAcpHarnessRows({
      hosts: [olderHost],
      builtinIds: new Set(),
      labels: {},
      displayNames: FORK_ACP_DISPLAY_NAMES,
      alwaysIds: FORK_ACP_ALWAYS_IDS,
    });
    expect(rows.map((row) => row.harness)).toEqual(["acp:copilot-cli"]);
    expect(rowUnreported(rows[0], olderHost)).toBe(true);
  });
});

it("names the three Copilot harnesses apart in Settings", () => {
  expect([
    nativeCodingAgentForHarness("copilot-native")?.displayName,
    COPILOT_SDK_ROW.name,
    FORK_ACP_DISPLAY_NAMES["acp:copilot-cli"],
  ]).toEqual(["GitHub Copilot in the terminal", "GitHub Copilot (SDK)", "Copilot ACP"]);
});
