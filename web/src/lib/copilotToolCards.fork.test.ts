// @vitest-environment node
// Copilot's own tool names in the transcript; names and arguments as the CLI records them.
import { FileText, Terminal } from "lucide-react";
import { describe, expect, it } from "vitest";

import { readOnlyReasonForForkSubagent, sessionWrapperLabel } from "./forkSubagentWrapper";
import { getFileEditDiff } from "./toolEditDiff";
import { iconForTool } from "./toolIcon";
import { formatToolRunLabel, formatToolTitle, shellToolCall } from "./toolTitle";

const COMMAND = { command: "Get-ChildItem", description: "List the files" };

describe("Copilot's tool cards", () => {
  it.each([
    ["powershell", COMMAND, "Get-ChildItem", Terminal],
    ["view", { path: "src/app.ts" }, "src/app.ts", FileText],
    ["create", { path: "src/new.ts", file_text: "a\n" }, "src/new.ts", FileText],
    ["edit", { path: "src/app.ts", old_str: "a", new_str: "b" }, "src/app.ts", FileText],
  ])("names what %s did", (name, args, shown, icon) => {
    expect(JSON.stringify(formatToolTitle(name, args))).toContain(shown);
    expect(iconForTool(name)).toBe(icon);
  });

  it("counts a run by what it did", () => {
    const run = ["powershell", "view", "create", "edit"].map((name) => ({ name }));
    expect(formatToolRunLabel(run)).toBe("Ran 1 shell command, read 1 file, edited 2 files");
  });

  it("shows a PowerShell call as a command", () => {
    expect(shellToolCall("powershell", COMMAND)?.command).toBe("Get-ChildItem");
  });

  it("shows an edit as a diff and a created file with its text", () => {
    const edit = getFileEditDiff("edit", { path: "a.ts", old_str: "one\ntwo", new_str: "one\n2" });
    expect(edit).toMatchObject({ additions: 1, removals: 1, files: [{ path: "a.ts" }] });
    const created = getFileEditDiff("create", { path: "b.ts", file_text: "one\ntwo\n" });
    expect(created?.files).toEqual([
      { path: "b.ts", kind: "write", text: "one\ntwo", additions: 0, removals: 0 },
    ]);
  });
});

describe("sessionWrapperLabel", () => {
  const mirror = { "omnigent.acp.subagent_id": "a1" };
  it.each([
    ["a sub-agent of the Copilot terminal", mirror, "copilot-native", "copilot-native-ui-subagent"],
    ["a sub-agent of an SDK harness", mirror, "copilot", null],
    ["a session with a wrapper", { "omnigent.wrapper": "x" }, "copilot-native", "x"],
    ["a session that is no sub-agent mirror", {}, "copilot-native", null],
    ["a session that is still loading", undefined, undefined, null],
  ])("of %s", (_, labels, harness, wrapper) => {
    expect(sessionWrapperLabel(labels, harness)).toBe(wrapper);
  });
});

describe("readOnlyReasonForForkSubagent", () => {
  const mirror = { "omnigent.acp.subagent_id": "a1" };
  it.each([
    [
      "a Copilot native sub-agent by harness",
      { labels: mirror, harness: "copilot-native" },
      "GitHub Copilot sub-agents are read-only",
    ],
    [
      "a Copilot SDK sub-agent by label",
      { labels: { ...mirror, "omnigent.unattended_harness": "copilot" } },
      "GitHub Copilot sub-agents are read-only",
    ],
    [
      "a Copilot ACP sub-agent by label",
      { labels: { ...mirror, "omnigent.unattended_harness": "acp:copilot-cli" } },
      "GitHub Copilot sub-agents are read-only",
    ],
    ["a top-level Copilot session", { labels: {}, harness: "copilot-native" }, null],
    [
      "a top-level fork retaining the mirror label",
      { kind: "default", labels: mirror, harness: "copilot-native" },
      null,
    ],
    [
      "a top-level sidebar row retaining the mirror label",
      { parent_session_id: null, labels: mirror, harness: "copilot-native" },
      null,
    ],
    ["a non-Copilot ACP sub-agent", { labels: mirror, harness: "devin" }, null],
  ])("for %s", (_, session, expected) => {
    expect(readOnlyReasonForForkSubagent(session, null)).toBe(expected);
  });
});
