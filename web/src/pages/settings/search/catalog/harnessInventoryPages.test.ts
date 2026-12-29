import { describe, expect, it } from "vitest";

import { catalogHarness, harnessRowEntries } from "./forkHarnessPages";
import {
  HARNESS_CARD_ENTRIES,
  HARNESS_CREDENTIAL_ENTRIES,
  HARNESS_DETAIL_ENTRIES,
  HARNESS_SETTINGS,
  harnessInventoryPage,
} from "./harnesses";

import { settingsItemPath } from "../settingsControl";
import { SETTINGS_ENTRIES } from ".";

type Row = Parameters<typeof harnessRowEntries>[0];

const GROK: Row = { harness: "acp:grok", name: "Grok", description: "" };

describe("harnessRowEntries", () => {
  it.each(["claude-native", "copilot", "acp:copilot-cli"] as const)(
    "gives the %s row the entries that search lists",
    (harness) => {
      const entries = harnessRowEntries({ harness, name: "Row name", description: "" });
      expect(catalogHarness(harness)).toBe(harness);
      expect(entries.card).toBe(HARNESS_CARD_ENTRIES.entry(harness));
      expect(entries.detail).toBe(HARNESS_DETAIL_ENTRIES.entry(harness));
      expect(entries.credential).toBe(HARNESS_CREDENTIAL_ENTRIES.entry(harness));
      for (const entry of Object.values(entries)) expect(SETTINGS_ENTRIES).toContain(entry);
    },
  );

  it("names a custom ACP agent's entries after its row", () => {
    const { card, detail, credential } = harnessRowEntries(GROK);
    expect(card).toMatchObject({
      id: "harness-acp-grok",
      label: "Grok",
      description: "",
      parts: { open: "Grok", settings: "Settings page of Grok", setUp: "Set up Grok" },
    });
    const page = { path: "/settings/harnesses/acp%3Agrok", page: "Grok" };
    expect(detail).toMatchObject({ ...page, id: "harness-acp-grok-detail", label: "Grok" });
    expect(credential).toMatchObject({
      ...page,
      id: "harness-acp-grok-credential",
      label: "Credential",
      description: "How Grok signs in on a machine, and changing it.",
      parts: { credentialAction: "Show sign-in steps" },
    });
    // Nothing of the entry it was renamed from is left, and search doesn't list it.
    expect(JSON.stringify([card, detail, credential])).not.toMatch(/copilot/i);
    expect(HARNESS_SETTINGS).not.toContain(card);
  });

  it("keeps a custom row's entries the same objects across renders", () => {
    expect(harnessRowEntries({ ...GROK })).toBe(harnessRowEntries(GROK));
    expect(harnessRowEntries({ ...GROK, name: "Grok 2" }).card.label).toBe("Grok 2");
  });
});

describe("Copilot harness entries", () => {
  it.each([
    { harness: "copilot", key: "copilot", name: "GitHub Copilot (SDK)", action: "Reconfigure" },
    {
      harness: "acp:copilot-cli",
      key: "acp-copilot-cli",
      name: "Copilot ACP",
      action: "Show sign-in steps",
    },
    {
      harness: "copilot-native",
      key: "copilot-native",
      name: "GitHub Copilot in the terminal",
      action: "Reconfigure",
    },
  ] as const)("gives $harness its own pages", ({ harness, key, name, action }) => {
    const { card, detail, credential } = harnessRowEntries({ harness, name, description: "" });
    expect([card.id, card.label]).toEqual([`harness-${key}`, name]);
    expect(detail).toMatchObject({ id: `harness-${key}-detail`, page: name, label: name });
    expect(settingsItemPath(detail)).toBe(
      `/settings/harnesses/${encodeURIComponent(harness)}#${detail.id}`,
    );
    expect(credential.id).toBe(`harness-${key}-credential`);
    expect(credential.parts.credentialAction).toBe(action);

    const page = harnessInventoryPage(harness);
    expect(page).toMatchObject({
      family: "copilot",
      harness,
      plugin: {
        id: `harness-${key}-plugin`,
        description: `A plugin's skills and MCP servers in ${name}.`,
        revealedBy: { entry: detail.id, part: "tab", choice: "Plugins" },
      },
      mcp: { id: `mcp-servers-${key}`, label: `MCP servers for ${name}` },
    });
    expect(page?.skill).toBeUndefined();
    // Copilot's MCP rows are read-only.
    expect(Object.keys(page?.mcp.parts ?? {})).not.toContain("enabled");
  });

  it("has no inventory for a harness the families don't cover", () => {
    expect(harnessInventoryPage("acp:grok")).toBeUndefined();
    expect(harnessInventoryPage("goose-native")).toBeUndefined();
  });
});

describe("Plugin search results", () => {
  // What tests/e2e_ui/appearance/test_settings_search.py counts in the browser. The terminal
  // Copilot loads the plugins of the same COPILOT_HOME as the other two.
  it("has one Plugin row for each harness with plugins, on that harness's page", () => {
    const rows = SETTINGS_ENTRIES.filter(
      (entry) => entry.section === "harnesses" && entry.label === "Plugin",
    );
    expect(rows.map((entry) => [entry.page, entry.harness ?? entry.path])).toEqual([
      ["Claude Code", "claude-native"],
      ["Codex", "codex-native"],
      ["GitHub Copilot in the terminal", "copilot-native"],
      ["Cursor", "cursor-native"],
      ["Pi", "pi-native"],
      ["GitHub Copilot (SDK)", "/settings/harnesses/copilot"],
      ["Copilot ACP", "/settings/harnesses/acp%3Acopilot-cli"],
    ]);
  });
});

describe("registered harness entries", () => {
  it("keeps every harness entry id unique and free of the hash separator", () => {
    const ids = HARNESS_SETTINGS.map((entry) => entry.id);
    expect(new Set(ids).size).toBe(ids.length);
    expect(ids.filter((id) => id.includes(":"))).toEqual([]);
  });

  it("names a native page's entries by its harness id", () => {
    const ids = HARNESS_SETTINGS.map((entry) => entry.id);
    expect(ids).toContain("mcp-servers-claude-native");
    expect(ids).toContain("harness-claude-native-plugin");
  });
});
