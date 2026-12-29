import { describe, expect, it } from "vitest";

import type { Host } from "@/hooks/useHosts";

import {
  ACP_AGENT_DESCRIPTION,
  advertisedAcpSlugs,
  agentHarnessName,
  buildAcpHarnessRows,
  builtinHarness,
  harnessKind,
  hostReportsHarness,
  rowUnreported,
} from "./harnessRows";

function host(patch: Partial<Host>): Host {
  return {
    host_id: "host-a",
    name: "Workstation",
    status: "online",
    configured_harnesses: {},
    ...patch,
  } as Host;
}

describe("advertisedAcpSlugs", () => {
  it("keeps valid acp:<slug> keys, sorted, and drops the rest", () => {
    const slugs = advertisedAcpSlugs(
      host({
        configured_harnesses: {
          "acp:zed-agent": true,
          "acp:copilot-cli": true,
          "acp:../escape": true,
          "acp:Bad_Name": true,
          "acp:": true,
          claude: true,
        },
      }),
    );
    expect(slugs).toEqual(["copilot-cli", "zed-agent"]);
  });

  it("returns nothing for a host without a readiness report", () => {
    expect(advertisedAcpSlugs(host({ configured_harnesses: undefined }))).toEqual([]);
  });
});

describe("buildAcpHarnessRows", () => {
  it("lists builtin rows with their label, and each online host's acp agent once", () => {
    const rows = buildAcpHarnessRows({
      hosts: [
        host({ host_id: "a", configured_harnesses: { "acp:copilot-cli": true } }),
        host({
          host_id: "b",
          configured_harnesses: { "acp:copilot-cli": true, "acp:kilo-code": true },
        }),
      ],
      builtinIds: new Set(["grok", "jcode"]),
      labels: { grok: "Grok Build", jcode: "Jcode" },
    });
    expect(rows.map((row) => [row.harness, row.name, row.kind])).toEqual([
      ["acp:copilot-cli", "Copilot ACP", "acp"],
      ["acp:kilo-code", "Kilo-code", "acp"],
      ["grok", "Grok Build", "acp"],
      ["jcode", "Jcode", "acp"],
    ]);
    expect(rows.every((row) => row.description === ACP_AGENT_DESCRIPTION)).toBe(true);
  });

  it("adds no acp agent from an offline host", () => {
    const rows = buildAcpHarnessRows({
      hosts: [host({ status: "offline", configured_harnesses: { "acp:zed-agent": true } })],
      builtinIds: new Set(),
      labels: {},
    });
    expect(rows).toEqual([]);
  });

  it("uses the display name override for a harness id", () => {
    const rows = buildAcpHarnessRows({
      hosts: [host({ configured_harnesses: { "acp:copilot-cli": true } })],
      builtinIds: new Set(),
      labels: {},
      displayNames: { "acp:copilot-cli": "Copilot ACP" },
    });
    expect(rows[0]?.name).toBe("Copilot ACP");
  });

  it("drops a builtin id that is spelled as an acp key, which the host lists separately", () => {
    const rows = buildAcpHarnessRows({
      hosts: [],
      builtinIds: new Set(["acp:grok", "grok"]),
      labels: {},
    });
    expect(rows.map((row) => row.harness)).toEqual(["grok"]);
  });
});

describe("hostReportsHarness and rowUnreported", () => {
  it("treats a missing key or a missing report as not reported", () => {
    expect(hostReportsHarness("grok", host({ configured_harnesses: { grok: "needs-auth" } }))).toBe(
      true,
    );
    expect(hostReportsHarness("grok", host({ configured_harnesses: {} }))).toBe(false);
    expect(hostReportsHarness("grok", host({ configured_harnesses: undefined }))).toBe(false);
    expect(hostReportsHarness("grok", null)).toBe(false);
  });

  it("never marks a native row unreported, so an older host keeps its neutral status", () => {
    expect(rowUnreported({ harness: "claude-native", kind: "native" }, host({}))).toBe(false);
  });

  it("marks a non-native row unreported only when a host is selected and omits it", () => {
    expect(rowUnreported({ harness: "grok", kind: "acp" }, host({}))).toBe(true);
    expect(rowUnreported({ harness: "copilot", kind: "sdk" }, host({}))).toBe(true);
    expect(rowUnreported({ harness: "grok", kind: "acp" }, null)).toBe(false);
  });
});

describe("builtinHarness", () => {
  it.each([
    ["acp:copilot-cli", "acp:copilot-cli"],
    ["acp:copilot-cli--review", "acp:copilot-cli"],
    ["acp:copilot-client", "acp:copilot-client"],
    ["acp:copilot-cli-helper", "acp:copilot-cli-helper"],
    ["acp:zed-agent", "acp:zed-agent"],
    ["copilot", "copilot"],
  ])("reads %s as %s", (harness, builtin) => {
    expect(builtinHarness(harness)).toBe(builtin);
  });

  it("lists an entry with other arguments under the person's name", () => {
    const rows = buildAcpHarnessRows({
      hosts: [
        host({
          configured_harnesses: {
            "acp:copilot-cli--review": true,
            "acp:copilot-cli-unattended": true,
          },
        }),
      ],
      builtinIds: new Set(),
      labels: {},
    });
    expect(rows.map((row) => row.name)).toEqual(["Review", "Copilot-cli-unattended"]);
  });
});

describe("harnessKind", () => {
  it.each([
    ["claude-native", "native"],
    ["native-codex", "native"],
    ["copilot-native", "native"],
    ["claude-sdk", "sdk"],
    ["openai-agents", "sdk"],
    ["codex", "sdk"],
    ["copilot", "sdk"],
    ["acp", "acp"],
    ["grok", "acp"],
    ["acp:copilot-cli", "acp"],
    ["acp:copilot-cli--work", "acp"],
    ["acp:my-agent", "acp"],
    ["acp:my-native", "acp"],
    ["acp:copilot-cli--native", "acp"],
    ["hermes", undefined],
    ["openapi", undefined],
  ])("reads %s as %s", (harness, kind) => {
    expect(harnessKind(harness)).toBe(kind);
  });

  it("takes what /v1/harnesses declares for an id it does not know", () => {
    const catalog = { labels: { hermes: "Hermes" }, acpHarnesses: new Set(["jcode"]) };
    expect(harnessKind("hermes", catalog)).toBe("sdk");
    expect(harnessKind("jcode", catalog)).toBe("acp");
  });
});

describe("agentHarnessName", () => {
  const labels = {
    codex: "Codex",
    copilot: "GitHub Copilot",
    "claude-sdk": "Claude SDK",
    "acp:zed-agent": "Zed",
  };

  it.each([
    ["copilot-native", "GitHub Copilot in the terminal"],
    ["claude-native", "Claude Code"],
    ["codex-native", "Codex"],
    ["copilot", "GitHub Copilot"],
    ["claude-sdk", "Claude SDK"],
    ["acp:zed-agent", "Zed"],
    ["acp:copilot-cli", "Copilot ACP"],
    // The id a host on older code derived from the entry's name.
    ["acp:copilot-acp", "Copilot ACP"],
    ["acp:copilot-cli--review", "Review"],
    ["acp:grok", "Grok"],
    ["unheard-of", "unheard-of"],
  ])("names %s %s", (harness, name) => {
    expect(agentHarnessName(harness, labels)).toBe(name);
  });
});
