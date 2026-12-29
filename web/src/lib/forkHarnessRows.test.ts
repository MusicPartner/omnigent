import { describe, expect, it } from "vitest";

import type { Host } from "@/hooks/useHosts";
import { buildAcpHarnessRows, rowUnreported } from "@/lib/harnessRows";
import { nativeCodingAgentForHarness } from "@/lib/nativeCodingAgents";

import { FORK_ACP_ALWAYS_IDS, FORK_ACP_DISPLAY_NAMES } from "./forkHarnessRows";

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

it("names the two Copilot harnesses apart in Settings", () => {
  expect([
    nativeCodingAgentForHarness("copilot-native")?.displayName,
    FORK_ACP_DISPLAY_NAMES["acp:copilot-cli"],
  ]).toEqual(["GitHub Copilot", "Copilot ACP"]);
});
