import { describe, expect, it } from "vitest";

import {
  HARNESS_SETTINGS,
  harnessInventoryPage,
  harnessRowEntries,
  hasMcpServerSwitch,
} from "./harnesses";

const COPILOT_SDK = { harness: "copilot", name: "GitHub Copilot", description: "" };
const COPILOT_CLI = { harness: "acp:copilot-cli", name: "GitHub Copilot CLI", description: "" };

function pageFor(row: typeof COPILOT_SDK) {
  const { detail } = harnessRowEntries(row);
  return harnessInventoryPage(row.harness, detail);
}

describe("harnessInventoryPage for the Copilot harnesses", () => {
  it.each([COPILOT_SDK, COPILOT_CLI])("lists the shared inventory for $harness", (row) => {
    const page = pageFor(row);
    expect(page?.family).toBe("copilot");
    expect(page?.harness).toBe(row.harness);
    expect(page?.skill).toBeUndefined();
  });

  it("keeps each Copilot page's entries apart from the other's", () => {
    const sdk = pageFor(COPILOT_SDK);
    const cli = pageFor(COPILOT_CLI);
    const ids = (page: ReturnType<typeof pageFor>) => [
      page?.detail.id,
      page?.plugin.id,
      page?.mcp.id,
    ];
    expect(ids(sdk)).not.toEqual(ids(cli));
    for (const id of [...ids(sdk), ...ids(cli)]) {
      expect(id).toBeDefined();
      expect(id).not.toContain(":");
    }
  });

  it("gives the Copilot MCP list no switch, since Copilot rows are read-only", () => {
    const page = pageFor(COPILOT_SDK);
    expect(Object.keys(page?.mcp.parts ?? {})).not.toContain("enabled");
    expect(hasMcpServerSwitch(page!.mcp)).toBe(false);
  });

  it("gives Claude and Codex MCP lists their per-server switch", () => {
    for (const harness of ["claude-native", "codex-native"]) {
      const { detail } = harnessRowEntries({ harness, name: harness, description: "" });
      expect(hasMcpServerSwitch(harnessInventoryPage(harness, detail)!.mcp)).toBe(true);
    }
  });

  it("uses the page's own detail entry, so its tabs and plugin link point at it", () => {
    const { detail } = harnessRowEntries(COPILOT_CLI);
    const page = harnessInventoryPage(COPILOT_CLI.harness, detail);
    expect(page?.detail).toBe(detail);
    expect(page?.plugin.revealedBy).toEqual({
      entry: detail.id,
      part: "tab",
      choice: "Plugins",
    });
  });

  it("has no inventory for a harness the families don't cover", () => {
    const { detail } = harnessRowEntries({ harness: "grok", name: "Grok", description: "" });
    expect(harnessInventoryPage("grok", detail)).toBeUndefined();
  });
});

describe("registered harness entries", () => {
  it("keeps every harness entry id unique", () => {
    const ids = HARNESS_SETTINGS.map((entry) => entry.id);
    expect(new Set(ids).size).toBe(ids.length);
  });

  it("names a native page's entries by its harness id", () => {
    const ids = HARNESS_SETTINGS.map((entry) => entry.id);
    expect(ids).toContain("mcp-servers-claude-native");
    expect(ids).toContain("harness-claude-native-plugin");
  });
});
