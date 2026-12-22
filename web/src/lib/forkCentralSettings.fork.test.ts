import { describe, expect, it } from "vitest";
import { adminGeneralSettingsAvailable, FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import {
  centralSettingDirty,
  centralSettingDraft,
  centralSettingErrorMessage,
  centralSettingForcesOn,
  centralSettingGroupReasonText,
  centralSettingHostFilterCount,
  centralSettingHostLabel,
  centralSettingHostNamesText,
  centralSettingHostRangeText,
  centralSettingHostsPath,
  centralSettingHostSummaryText,
  centralSettingInlineHostsText,
  centralSettingNumberHint,
  centralSettingReasonText,
  groupCentralSettingHostsByReason,
  centralSettingStateKey,
  centralSettingUpdate,
  centralSettingValueText,
  parseCentralSettingListText,
  withSavedCentralSetting,
  type CentralSetting,
  type CentralSettingHostSummary,
} from "./forkCentralSettings";

const NO_HOSTS: CentralSettingHostSummary = {
  total: 0,
  applies: 0,
  unsupported: 0,
  exceptions: [],
  exceptions_total: 0,
};

function summary(applies: number, unsupported: number): CentralSettingHostSummary {
  return {
    total: applies + unsupported,
    applies,
    unsupported,
    exceptions: [],
    exceptions_total: unsupported,
  };
}

describe("central setting inline host names", () => {
  it("names the applying hosts, comma separated", () => {
    expect(centralSettingInlineHostsText(["host-a", "host-b"])).toBe("Applies on host-a, host-b");
    expect(centralSettingInlineHostsText(["host-a"])).toBe("Applies on host-a");
  });

  it("says no host applies when none does", () => {
    expect(centralSettingInlineHostsText([])).toBe("Applies on no hosts");
  });

  it("uses the host id when the host has no name", () => {
    expect(
      centralSettingHostLabel({ host_id: "h7", name: "", status: "applies", reason: null }),
    ).toBe("h7");
    expect(
      centralSettingHostLabel({ host_id: "h7", name: "Build", status: "applies", reason: null }),
    ).toBe("Build");
  });
});

describe("central setting reasons and groups", () => {
  it("capitalises a reason and gives a fallback when there is none", () => {
    expect(centralSettingReasonText("needs the flag.")).toBe("Needs the flag.");
    expect(centralSettingReasonText(null)).toBe("No reason given");
  });

  it("groups the unsupported hosts by reason, in first-seen order, and skips applying hosts", () => {
    const groups = groupCentralSettingHostsByReason([
      { host_id: "1", name: "a", status: "unsupported", reason: "old client" },
      { host_id: "2", name: "ok", status: "applies", reason: null },
      { host_id: "3", name: "b", status: "unsupported", reason: "Old client" },
      { host_id: "4", name: "c", status: "unsupported", reason: null },
    ]);
    expect(groups.map((group) => [group.reason, group.hosts.map((h) => h.name)])).toEqual([
      ["Old client", ["a", "b"]],
      ["No reason given", ["c"]],
    ]);
  });

  it("joins names with and, truncating after three and counting the rest", () => {
    expect(centralSettingHostNamesText(["a"])).toBe("a");
    expect(centralSettingHostNamesText(["a", "b"])).toBe("a and b");
    expect(centralSettingHostNamesText(["a", "b", "c"])).toBe("a, b and c");
    expect(centralSettingHostNamesText(["a", "b", "c", "d", "e"])).toBe("a, b, c and 2 more");
  });

  it("drops a trailing full stop from a group's reason", () => {
    expect(centralSettingGroupReasonText({ reason: "Needs the flag.", hosts: [] })).toBe(
      "Needs the flag",
    );
  });

  it("counts the hosts each filter segment holds", () => {
    const counts = summary(118, 2);
    expect(centralSettingHostFilterCount(counts, "all")).toBe(120);
    expect(centralSettingHostFilterCount(counts, "applies")).toBe(118);
    expect(centralSettingHostFilterCount(counts, "unsupported")).toBe(2);
  });
});

describe("central setting host summary text", () => {
  it("says every host applies when none is an exception", () => {
    expect(centralSettingHostSummaryText(summary(100, 0))).toBe("Applies on all 100 hosts");
    expect(centralSettingHostSummaryText(summary(1, 0))).toBe("Applies on 1 host");
  });

  it("gives the split with the number that cannot apply", () => {
    expect(centralSettingHostSummaryText(summary(98, 2))).toBe(
      "Applies on 98 of 100 hosts · 2 cannot apply",
    );
    expect(centralSettingHostSummaryText(summary(0, 1))).toBe(
      "Applies on 0 of 1 host · 1 cannot apply",
    );
  });
});

describe("central setting host list path", () => {
  it("names the setting, the status, the name filter and the page", () => {
    expect(
      centralSettingHostsPath({
        name: "outbound_privacy",
        status: "unsupported",
        query: "build 01",
        offset: 50,
        limit: 50,
      }),
    ).toBe(
      "/v1/central-settings/outbound_privacy/hosts?status=unsupported&q=build+01&offset=50&limit=50",
    );
  });

  it("encodes the setting name", () => {
    expect(
      centralSettingHostsPath({ name: "a/b", status: "all", query: "", offset: 0, limit: 50 }),
    ).toContain("/v1/central-settings/a%2Fb/hosts?");
  });
});

describe("central setting host range text", () => {
  it("shows the rows of the page within the total", () => {
    expect(centralSettingHostRangeText(0, 50, 120)).toBe("Showing 1–50 of 120");
    expect(centralSettingHostRangeText(100, 20, 120)).toBe("Showing 101–120 of 120");
  });

  it("says when no host matches", () => {
    expect(centralSettingHostRangeText(0, 0, 0)).toBe("No hosts match");
    expect(centralSettingHostRangeText(50, 0, 10)).toBe("No hosts match");
  });
});

function boolSetting(overrides: Partial<Extract<CentralSetting, { value_type: "bool" }>> = {}) {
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
    host_summary: NO_HOSTS,
    ...overrides,
  } as CentralSetting;
}

function listSetting(
  overrides: Partial<Extract<CentralSetting, { value_type: "string_list" }>> = {},
) {
  return {
    name: "azure_devops_hosts",
    title: "Azure DevOps hosts",
    description: "Server hosts runners may use.",
    value_type: "string_list",
    modes: ["host_decides", "enforced"],
    mode: "enforced",
    value: ["devops.example.com", "tfs.example.com"],
    allowed_values: null,
    pinned: false,
    pinned_source: null,
    pinned_key: null,
    applies: "new_sessions",
    stricter_locally: false,
    host_summary: NO_HOSTS,
    ...overrides,
  } as CentralSetting;
}

/** Enforced can only turn the setting on, as the fail-closed credentials setting does. */
function onlySetting(overrides: Partial<Extract<CentralSetting, { value_type: "bool" }>> = {}) {
  return boolSetting({
    name: "credentials_fail_closed",
    title: "Fail closed on credentials",
    description: "Stop runners that cannot read their credentials.",
    allowed_values: [true],
    stricter_locally: false,
    ...overrides,
  });
}

describe("centralSettingForcesOn", () => {
  it("is true only for an enforced bool setting whose allowed values are just on", () => {
    expect(centralSettingForcesOn(onlySetting(), "enforced")).toBe(true);
    expect(centralSettingForcesOn(onlySetting(), "host_decides")).toBe(false);
    expect(centralSettingForcesOn(boolSetting({ allowed_values: [true, false] }), "enforced")).toBe(
      false,
    );
    expect(centralSettingForcesOn(boolSetting({ allowed_values: null }), "enforced")).toBe(false);
    expect(centralSettingForcesOn(listSetting(), "enforced")).toBe(false);
  });
});

describe("centralSettingUpdate for a forced-on setting", () => {
  it("sends on under Enforced even when the draft still holds off", () => {
    const setting = onlySetting();
    const draft = { ...centralSettingDraft(setting), mode: "enforced" as const, boolValue: false };
    expect(centralSettingUpdate(setting, draft)).toEqual({ mode: "enforced", value: true });
  });

  it("keeps the switch value under Host decides", () => {
    const setting = onlySetting();
    const draft = { ...centralSettingDraft(setting), boolValue: false };
    expect(centralSettingUpdate(setting, draft)).toEqual({ mode: "host_decides", value: false });
  });
});

describe("a setting with unrestricted allowed values", () => {
  it("keeps a normal switch value under Enforced", () => {
    const setting = boolSetting({ name: "request_secret", allowed_values: [true, false] });
    const draft = { ...centralSettingDraft(setting), mode: "enforced" as const, boolValue: false };
    expect(centralSettingUpdate(setting, draft)).toEqual({ mode: "enforced", value: false });
  });
});

describe("parseCentralSettingListText", () => {
  it("keeps one entry per line, trimmed, without blank lines", () => {
    expect(parseCentralSettingListText("  a.example.com \r\n\n b.example.com\n   \n")).toEqual([
      "a.example.com",
      "b.example.com",
    ]);
  });

  it("returns no entries for empty text", () => {
    expect(parseCentralSettingListText("")).toEqual([]);
  });
});

describe("centralSettingUpdate", () => {
  it("sends the boolean draft for a bool setting", () => {
    const setting = boolSetting();
    const draft = { ...centralSettingDraft(setting), mode: "enforced" as const, boolValue: true };
    expect(centralSettingUpdate(setting, draft)).toEqual({ mode: "enforced", value: true });
  });

  it("sends the parsed entries for a string-list setting", () => {
    const setting = listSetting();
    const draft = { ...centralSettingDraft(setting), text: " x.example.com \n\ny.example.com" };
    expect(centralSettingUpdate(setting, draft)).toEqual({
      mode: "enforced",
      value: ["x.example.com", "y.example.com"],
    });
  });
});

describe("centralSettingDirty", () => {
  it("is clean until the draft differs from the saved setting", () => {
    const setting = listSetting();
    const draft = centralSettingDraft(setting);
    expect(centralSettingDirty(setting, draft)).toBe(false);
    expect(centralSettingDirty(setting, { ...draft, mode: "host_decides" })).toBe(true);
    expect(centralSettingDirty(setting, { ...draft, text: "" })).toBe(true);
  });

  it("ignores blank lines and spaces that save to the same list", () => {
    const setting = listSetting();
    const draft = centralSettingDraft(setting);
    const padded = `\n  ${draft.text.split("\n").join("\n\n")}  \n`;
    expect(centralSettingDirty(setting, { ...draft, text: padded })).toBe(false);
  });

  it("tracks the switch of a bool setting", () => {
    const setting = boolSetting({ value: true });
    const draft = centralSettingDraft(setting);
    expect(centralSettingDirty(setting, { ...draft, boolValue: false })).toBe(true);
  });
});

type NumberSetting = Extract<CentralSetting, { value_type: "number" }>;
type TextSetting = Extract<CentralSetting, { value_type: "text" }>;

function numberSetting(overrides: Partial<NumberSetting> = {}): NumberSetting {
  const limits = { minimum: 100_000, maximum: null, unit: "tokens" };
  return {
    ...boolSetting(),
    value_type: "number",
    value: 200_000,
    ...limits,
    ...overrides,
  } as NumberSetting;
}

function textSetting(overrides: Partial<TextSetting> = {}): TextSetting {
  return {
    ...boolSetting(),
    value_type: "text",
    value: "cli",
    max_length: 40,
    ...overrides,
  } as TextSetting;
}

describe("number and text settings", () => {
  it.each([
    [numberSetting(), "enforced", " 150000 ", 150_000],
    [numberSetting(), "enforced", "0200000", 200_000],
    // The server explains why text is not a number.
    [numberSetting(), "enforced", "1e5", "1e5"],
    [numberSetting(), "enforced", "", ""],
    [numberSetting(), "host_decides", "abc", 200_000],
    [textSetting(), "enforced", " sdk ", "sdk"],
    [textSetting(), "enforced", "", ""],
    [textSetting(), "host_decides", "", "cli"],
  ] as const)("saves a draft of %o in %s with %j as %j", (setting, mode, text, value) => {
    const draft = { ...centralSettingDraft(setting), mode, text };
    expect(centralSettingUpdate(setting, draft)).toEqual({ mode, value });
  });

  it("is clean until the typed value differs", () => {
    const setting = numberSetting({ mode: "enforced" });
    const draft = centralSettingDraft(setting);
    expect(draft.text).toBe("200000");
    expect(centralSettingDirty(setting, { ...draft, text: " 0200000 " })).toBe(false);
    expect(centralSettingDirty(setting, { ...draft, text: "200001" })).toBe(true);
    expect(centralSettingDirty(textSetting(), centralSettingDraft(textSetting()))).toBe(false);
  });

  it("shows the value with its unit, and the limits", () => {
    const mode = "enforced";
    expect(centralSettingValueText(numberSetting({ mode }))).toBe("200,000 tokens");
    expect(centralSettingValueText(numberSetting({ mode, unit: null, value: 0 }))).toBe("0");
    expect(centralSettingValueText(textSetting({ mode }))).toBe("cli");
    expect(centralSettingValueText(textSetting())).toMatch(/^Nothing is enforced/);
    expect(centralSettingNumberHint(numberSetting())).toBe("tokens, at least 100,000");
    expect(
      centralSettingNumberHint(numberSetting({ unit: null, minimum: 0, maximum: 5_000 })),
    ).toBe("at least 0, at most 5,000");
    expect(centralSettingNumberHint(numberSetting({ unit: null, minimum: null }))).toBe("");
  });
});

describe("centralSettingStateKey", () => {
  it("changes when the saved mode or value changes", () => {
    const before = boolSetting({ mode: "host_decides", value: false });
    expect(centralSettingStateKey(boolSetting({ mode: "enforced", value: false }))).not.toBe(
      centralSettingStateKey(before),
    );
    expect(centralSettingStateKey(boolSetting({ value: true }))).not.toBe(
      centralSettingStateKey(before),
    );
  });

  it("is stable for an unchanged setting", () => {
    expect(centralSettingStateKey(boolSetting())).toBe(centralSettingStateKey(boolSetting()));
  });
});

describe("withSavedCentralSetting", () => {
  it("replaces only the saved setting", () => {
    const first = boolSetting({ name: "first" });
    const second = listSetting({ name: "second" });
    const saved = boolSetting({ name: "first", mode: "enforced", value: true });
    expect(withSavedCentralSetting([first, second], saved)).toEqual([saved, second]);
  });
});

describe("centralSettingErrorMessage", () => {
  it("prefers the server's error message", () => {
    expect(
      centralSettingErrorMessage(409, { error: { message: "Pinned by the deployment." } }),
    ).toBe("Pinned by the deployment.");
  });

  it("accepts a plain detail string", () => {
    expect(centralSettingErrorMessage(422, { detail: "Entries must be hostnames." })).toBe(
      "Entries must be hostnames.",
    );
  });

  it("falls back to a message for the status when the body has none", () => {
    expect(centralSettingErrorMessage(409, null)).toBe(
      "This setting is pinned by the server configuration.",
    );
    expect(centralSettingErrorMessage(422, { detail: [{ msg: "bad" }] })).toBe(
      "The value is not valid for this setting.",
    );
    expect(centralSettingErrorMessage(500, undefined)).toBe(
      "Could not save the setting (HTTP 500).",
    );
  });
});

describe("adminGeneralSettingsAvailable with central settings", () => {
  it("shows the Admin page while central settings are on, with no other admin setting", () => {
    const on = { ...FALLBACK_SERVER_INFO, features: { central_settings: true } };
    expect(adminGeneralSettingsAvailable(on)).toBe(true);
  });

  it("stays hidden when neither central settings nor another admin setting is on", () => {
    const off = { ...FALLBACK_SERVER_INFO, features: { central_settings: false } };
    expect(adminGeneralSettingsAvailable(off)).toBe(false);
  });
});
