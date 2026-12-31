import { readdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { SETTINGS_ENTRIES } from "./catalog";
import {
  CENTRAL_SETTING_ENTRIES,
  centralSettingEntry,
  FORK_SETTINGS,
  HARNESS_VERSION_ENTRIES,
  MODEL_CONNECTIONS_ENTRY,
} from "./catalog/forkSettings";
import { harnessOfSettingsEntry } from "./catalog/harnesses";
import type { SettingsAvailability } from "./catalog/types";
import { settingsItemPath } from "./settingsControl";
import { searchSettings, settingsSearchTargets } from "./settingsSearchIndex";
import type { ForkSettingsFeatures } from "./useForkSettingsFeatures";

const FORK_PACKAGE = join(dirname(fileURLToPath(import.meta.url)), "../../../../../omnigent/_fork");
const SECTIONS = [
  { id: "admin", label: "Admin" },
  { id: "harnesses", label: "Harnesses" },
] as const;

function found(query: string, forkFeatures: Partial<ForkSettingsFeatures>): string[] {
  const availability = {
    adminView: true,
    integrationProviders: {},
    forkFeatures: {
      centralSettings: false,
      harnessVersions: false,
      ...forkFeatures,
    },
  } as unknown as SettingsAvailability;
  const targets = settingsSearchTargets(SETTINGS_ENTRIES, SECTIONS, availability);
  return searchSettings(query, targets).map((result) => result.target.key);
}

describe("the fork's settings in Settings search", () => {
  it.each([
    ["Check for updates", "harnessVersions", "harness-update-check"],
    ["Codex version", "harnessVersions", "harness-codex-native-version"],
    ["Copilot ACP version", "harnessVersions", "harness-acp-copilot-cli-version"],
    ["Outbound privacy", "centralSettings", "central-setting-outbound_privacy"],
    ["Central settings", "centralSettings", "central-settings"],
    // A word this setting was known by before it was renamed.
    ["telemetry", "centralSettings", "central-setting-outbound_privacy"],
  ] as const)("finds %s only while the server offers it", (query, feature, key) => {
    expect(found(query, { [feature]: true })).toContain(key);
    expect(found(query, {})).not.toContain(key);
  });

  it.each([
    ["Model connections", "model-connections"],
    ["Gateway URL", "model-connections:url"],
    ["New connection", "model-connections:new"],
    ["billing", "model-connections"],
    // Words this page was known by before it was renamed.
    ["managed connection", "model-connections"],
  ])("finds %s on every server", (query, key) => {
    expect(found(query, {})).toContain(key);
  });

  it("finds the Copilot harnesses' own pages", () => {
    expect(found("GitHub Copilot (SDK)", {})).toContain("harness-copilot-detail");
    expect(found("Copilot ACP", {})).toContain("harness-acp-copilot-cli-detail");
  });

  it("finds the Copilot harnesses by hidden words and their kind", () => {
    const pages = ["harness-copilot-detail", "harness-acp-copilot-cli-detail"];
    expect(found("Copilot CLI", {})).toEqual(expect.arrayContaining(pages));
    expect(found("SDK", {})).toContain("harness-copilot-detail");
  });

  // Search shows ten rows.
  it.each([
    [
      "copilot",
      [/^harness-copilot-native\b/, /^harness-acp-copilot-cli\b/, /^harness-copilot(?!-native)/],
    ],
    ["claude", [/^harness-claude-native\b/]],
    ["codex", [/^harness-codex-native\b/]],
  ])("shows every %s harness among the first ten results", (query, kinds) => {
    const all = { centralSettings: true, modelConnections: true, harnessVersions: true };
    const shown = found(query, all).slice(0, 10);
    for (const kind of kinds) expect(shown).toContainEqual(expect.stringMatching(kind));
  });

  it("leads a model connections result to that page, outside the Harnesses page", () => {
    expect(settingsItemPath(MODEL_CONNECTIONS_ENTRY, "new")).toBe(
      "/settings/connections#model-connections:new",
    );
  });

  it("leads each harness's version to its card, and hides it with a harness that isn't offered", () => {
    for (const harness of HARNESS_VERSION_ENTRIES.members) {
      const entry = HARNESS_VERSION_ENTRIES.entry(harness);
      expect(harnessOfSettingsEntry(entry)).toBe(harness);
      expect(SETTINGS_ENTRIES.map(({ id }) => id)).toContain(entry.revealedBy);
    }
  });

  it("gives every entry an id of its own that a settings hash can hold", () => {
    const ids = FORK_SETTINGS.map((entry) => entry.id);
    expect(new Set(ids).size).toBe(ids.length);
    expect(ids.filter((id) => id.includes(":"))).toEqual([]);
  });
});

describe("centralSettingEntry", () => {
  const known = {
    name: "outbound_privacy",
    title: "Outbound privacy",
    description: "From the server.",
    value_type: "bool",
  } as const;

  it("is the catalog's entry for a setting this build knows", () => {
    expect(centralSettingEntry(known)).toBe(CENTRAL_SETTING_ENTRIES.entry("outbound_privacy"));
  });

  it("is named by the server for an unknown or retitled setting, and stays the same object", () => {
    for (const setting of [
      { ...known, name: "newer_setting", title: "Newer setting" },
      { ...known, title: "Privacy" },
    ]) {
      const entry = centralSettingEntry(setting);
      expect(entry).toMatchObject({
        id: `central-setting-${setting.name}`,
        label: setting.title,
        description: "From the server.",
        parts: { value: setting.title, mode: `${setting.title} mode` },
      });
      expect(centralSettingEntry({ ...setting })).toBe(entry);
    }
  });
});

it("titles the central settings as the server registers them", () => {
  const registered = readdirSync(FORK_PACKAGE, { recursive: true, encoding: "utf8" })
    .filter((file) => file.endsWith(".py"))
    .flatMap((file) =>
      [
        ...readFileSync(join(FORK_PACKAGE, file), "utf8").matchAll(
          /\bCentralSetting\(\s*name=[^,]+,\s*title="([^"]+)"/g,
        ),
      ].map((match) => match[1]),
    );
  expect(registered.length).toBeGreaterThan(0);
  expect(CENTRAL_SETTING_ENTRIES.entries.map((entry) => entry.label).toSorted()).toEqual(
    registered.toSorted(),
  );
});
