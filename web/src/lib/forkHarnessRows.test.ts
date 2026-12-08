import { describe, expect, it } from "vitest";

import type { Host } from "@/hooks/useHosts";
import {
  acpAgentName,
  advertisedAcpSlugs,
  buildForkHarnessRows,
  forkHarnessStatus,
} from "./forkHarnessRows";

function host(
  configured: Record<string, boolean | string> | null | undefined,
  overrides: Partial<Host> = {},
): Host {
  return {
    host_id: "h1",
    name: "Workstation",
    owner: "u",
    status: "online",
    configured_harnesses: configured,
    ...overrides,
  };
}

const COPILOT = buildForkHarnessRows([])[0];

describe("advertisedAcpSlugs", () => {
  it("keeps valid acp keys sorted and drops bare, invalid and non-acp keys", () => {
    const slugs = advertisedAcpSlugs(
      host({
        "acp:zed": true,
        "acp:copilot-cli": true,
        acp: true,
        "acp:../x": true,
        "acp:Bad": true,
        copilot: true,
      }),
    );
    expect(slugs).toEqual(["copilot-cli", "zed"]);
  });

  it("returns nothing when the host reports no readiness", () => {
    expect(advertisedAcpSlugs(host(null))).toEqual([]);
  });
});

describe("acpAgentName", () => {
  it("names the Copilot CLI and title-cases an unknown agent", () => {
    expect(acpAgentName("copilot-cli")).toBe("GitHub Copilot CLI");
    expect(acpAgentName("kilocode")).toBe("Kilocode");
  });
});

describe("buildForkHarnessRows", () => {
  it("lists Copilot alone when no host reports ACP agents", () => {
    expect(buildForkHarnessRows([host({ "claude-native": true })]).map((r) => r.harness)).toEqual([
      "copilot",
    ]);
  });

  it("adds each ACP agent once across online hosts and skips offline hosts", () => {
    const rows = buildForkHarnessRows([
      host({ "acp:kilocode": true }),
      host({ "acp:kilocode": "needs-auth", "acp:copilot-cli": true }, { host_id: "h2" }),
      host({ "acp:hidden": true }, { host_id: "h3", status: "offline" }),
    ]);
    expect(rows.map((r) => [r.harness, r.kind])).toEqual([
      ["copilot", "sdk"],
      ["acp:copilot-cli", "acp"],
      ["acp:kilocode", "acp"],
    ]);
    expect(rows[2].name).toBe("Kilocode");
  });
});

describe("forkHarnessStatus", () => {
  it("is ready without a hint when the host reports true", () => {
    expect(forkHarnessStatus(COPILOT, host({ copilot: true }))).toEqual({
      ready: true,
      unknown: false,
      reason: null,
      hint: null,
    });
  });

  it("tells a signed-out Copilot user to run copilot login", () => {
    const status = forkHarnessStatus(COPILOT, host({ copilot: "needs-auth" }));
    expect(status).toMatchObject({ ready: false, unknown: false, reason: "needs-auth" });
    expect(status.hint).toContain("copilot login");
    expect(status.hint).toContain("Workstation");
  });

  it.each([
    ["binary-missing", "Install"],
    ["version-too-low", "Update"],
    ["unconfigured", "Set up"],
  ])("gives an ACP agent a %s hint", (reason, verb) => {
    const row = buildForkHarnessRows([host({ "acp:kilocode": true })])[1];
    const value = reason === "unconfigured" ? false : reason;
    const status = forkHarnessStatus(row, host({ "acp:kilocode": value }));
    expect(status.reason).toBe(reason);
    expect(status.hint).toBe(`${verb} Kilocode on Workstation.`);
  });

  it("is unknown, with no hint, when the host does not report the row or any readiness", () => {
    const unknown = { ready: false, unknown: true, reason: null, hint: null };
    expect(forkHarnessStatus(COPILOT, host({ "claude-native": true }))).toEqual(unknown);
    expect(forkHarnessStatus(COPILOT, host(undefined))).toEqual(unknown);
    expect(forkHarnessStatus(COPILOT, null)).toEqual(unknown);
  });
});
