import { describe, expect, it } from "vitest";

import type { Host } from "@/hooks/useHosts";
import { buildAcpHarnessRows } from "@/lib/harnessRows";

import { COPILOT_SDK_ROW, FORK_ACP_DISPLAY_NAMES, FORK_GRID_ROWS } from "./forkHarnessRows";

describe("fork grid rows", () => {
  it("adds the Copilot SDK as an SDK row on the main grid", () => {
    expect(FORK_GRID_ROWS).toEqual([COPILOT_SDK_ROW]);
    expect(COPILOT_SDK_ROW).toMatchObject({ harness: "copilot", kind: "sdk" });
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
      ["acp:copilot-cli", "GitHub Copilot CLI"],
    ]);
  });
});
