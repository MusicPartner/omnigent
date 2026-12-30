// Which chat commands the page offers GitHub Copilot's forms, and how /compact reaches each.
import { describe, expect, it } from "vitest";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import {
  copilotTerminalMcpNote,
  readsTheChat,
  reportsLiveMcp,
  takesLoopTimers,
} from "@/lib/forkCopilotCommands";
import { copilotCompactRoute } from "@/lib/forkCopilotCommandsCompact";
import { forkTargetCarriesHistory } from "@/lib/forkHarness";
import { composerOffersClear, composerOffersLoop, composerOffersRewind } from "@/pages/ChatPage";
import { isCompactControl } from "@/store/chatStore";

const SERVER = {
  ...FALLBACK_SERVER_INFO,
  session_event_types: ["clear"],
  session_claude_sdk_clear: true,
  session_rewind: true,
  session_loops: true,
};

describe("the commands of a Copilot session", () => {
  it.each([
    // [session harness, its agent's harness, /clear and /loop, /rewind, /compact]
    ["copilot", null, true, true, "control"],
    // A session on ACP names no agent; its bound agent does.
    ["acp", "acp:copilot-cli", true, true, "message"],
    ["acp:copilot-cli", null, true, true, "message"],
    ["acp", "acp:another-agent", true, true, null],
    ["acp", undefined, true, true, null],
    // A new terminal gets the history as text; /compact goes there as for any terminal.
    ["copilot-native", "copilot-native", true, true, null],
    ["openai-agents", null, false, false, null],
  ] as const)("%s with the agent %s", (harness, agent, loops, rewinds, compact) => {
    expect(readsTheChat(harness)).toBe(rewinds && harness !== "copilot-native");
    expect(reportsLiveMcp(harness)).toBe(rewinds);
    expect(composerOffersClear(harness, SERVER)).toBe(loops);
    expect(composerOffersRewind(harness, SERVER)).toBe(rewinds);
    expect(takesLoopTimers(harness)).toBe(loops);
    expect(composerOffersLoop(harness, SERVER, { labels: {} })).toBe(loops);
    expect(copilotCompactRoute(harness, agent)).toBe(compact);
    expect(isCompactControl(harness, "/compact")).toBe(compact === "control");
  });

  it("offers no /clear or /rewind where the server cannot continue in a new session", () => {
    expect(composerOffersClear("copilot", FALLBACK_SERVER_INFO)).toBe(false);
    expect(composerOffersRewind("copilot", FALLBACK_SERVER_INFO)).toBe(false);
  });
});

it.each([
  // [session harness, may the viewer switch servers, is GitHub Copilot's own note shown]
  ["copilot-native", true, true],
  ["copilot-native", false, false],
  ["claude-native", true, false],
] as const)("%s says what Enable and Disable do: %s", (harness, canToggle, shown) => {
  const answer = { live: true, can_toggle: true, servers: [] };
  const note = copilotTerminalMcpNote(harness, answer, canToggle);
  expect(note?.includes("GitHub Copilot’s /mcp") ?? false).toBe(shown);
  expect(copilotTerminalMcpNote(harness, null, canToggle)).toBeUndefined();
});

it.each(["copilot", "acp:copilot-cli", "acp:copilot-cli--mine", "copilot-native"])(
  "a fork into %s keeps the chat's history",
  (harness) => {
    expect(forkTargetCarriesHistory(harness)).toBe(true);
  },
);
