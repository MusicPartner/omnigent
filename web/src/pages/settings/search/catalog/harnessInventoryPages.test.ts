import { describe, expect, it } from "vitest";

import { harnessRowEntries, hasMcpServerSwitch, rowInventoryPage } from "./forkHarnessPages";
import { HARNESS_CARD_ENTRIES, HARNESS_DETAIL_ENTRIES, HARNESS_SETTINGS } from "./harnesses";

type Row = Parameters<typeof harnessRowEntries>[0];

const COPILOT_SDK: Row = {
  harness: "copilot",
  name: "GitHub Copilot SDK",
  description: "SDK row.",
  kind: "sdk",
};
const COPILOT_CLI: Row = {
  harness: "acp:copilot-cli",
  name: "GitHub Copilot CLI",
  description: "",
  kind: "acp",
};
const GROK: Row = { harness: "acp:grok", name: "Grok", description: "", kind: "acp" };

function pageFor(row: Row) {
  return rowInventoryPage(row.harness, harnessRowEntries(row).detail);
}

describe("harnessRowEntries", () => {
  it("gives a native row the entries that search lists", () => {
    const row: Row = {
      harness: "claude-native",
      name: "Claude Code",
      description: "",
      kind: "native",
    };
    const entries = harnessRowEntries(row);
    expect(entries.card).toBe(HARNESS_CARD_ENTRIES.entry("claude-native"));
    expect(entries.detail).toBe(HARNESS_DETAIL_ENTRIES.entry("claude-native"));
  });

  it.each([
    { row: COPILOT_SDK, key: "copilot", inventory: true },
    { row: COPILOT_CLI, key: "acp-copilot-cli", inventory: true },
    { row: GROK, key: "acp-grok", inventory: false },
  ])("names a $row.harness row's entries after the row", ({ row, key, inventory }) => {
    const { card, detail, credential } = harnessRowEntries(row);
    expect([card.id, card.label, card.description]).toEqual([
      `harness-${key}`,
      row.name,
      row.description,
    ]);
    expect(card.parts).toMatchObject({
      open: row.name,
      settings: `${row.name} settings`,
      setUp: `Set up ${row.name}`,
    });
    expect(detail).toMatchObject({
      id: `harness-${key}-detail`,
      harness: row.harness,
      page: row.name,
      label: row.name,
      description: inventory
        ? `${row.name} on a machine: its MCP servers, skills and plugins, and its setup.`
        : `${row.name} on a machine, and how to set it up.`,
    });
    expect("tab" in detail.parts).toBe(inventory);
    expect(credential).toMatchObject({
      id: `harness-${key}-credential`,
      harness: row.harness,
      page: row.name,
      label: "Credential",
      description: `How ${row.name} signs in on a machine, and changing it.`,
    });
    expect(credential.parts.credentialAction).toBe(
      row.kind === "acp" ? "Show sign-in steps" : "Reconfigure",
    );
    // Nothing of the native entry it was renamed from is left.
    expect(JSON.stringify([card, detail, credential])).not.toMatch(
      /claude-native|Claude Code|goose/i,
    );
  });
});

describe("rowInventoryPage for the Copilot harnesses", () => {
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
    expect(ids(sdk)).toEqual([
      "harness-copilot-detail",
      "harness-copilot-plugin",
      "mcp-servers-copilot",
    ]);
    expect(ids(cli)).toEqual([
      "harness-acp-copilot-cli-detail",
      "harness-acp-copilot-cli-plugin",
      "mcp-servers-acp-copilot-cli",
    ]);
    expect(sdk?.mcp.label).toBe("MCP servers for GitHub Copilot SDK");
    expect(cli?.plugin.description).toBe(
      "A plugin's skills and MCP servers in GitHub Copilot CLI.",
    );
  });

  it("gives the Copilot MCP list no switch, since Copilot rows are read-only", () => {
    const page = pageFor(COPILOT_SDK);
    expect(Object.keys(page?.mcp.parts ?? {})).not.toContain("enabled");
    expect(hasMcpServerSwitch(page!.mcp)).toBe(false);
  });

  it("gives Claude and Codex MCP lists their per-server switch", () => {
    for (const harness of ["claude-native", "codex-native"]) {
      const row: Row = { harness, name: harness, description: "", kind: "native" };
      expect(hasMcpServerSwitch(pageFor(row)!.mcp)).toBe(true);
    }
  });

  it("uses the page's own detail entry, so its tabs and plugin link point at it", () => {
    const { detail } = harnessRowEntries(COPILOT_CLI);
    const page = rowInventoryPage(COPILOT_CLI.harness, detail);
    expect(page?.detail).toBe(detail);
    expect(page?.plugin.revealedBy).toEqual({
      entry: detail.id,
      part: "tab",
      choice: "Plugins",
    });
  });

  it("has no inventory for a harness the families don't cover", () => {
    expect(pageFor(GROK)).toBeUndefined();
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
