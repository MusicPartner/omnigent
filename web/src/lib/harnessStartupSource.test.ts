import { describe, expect, it } from "vitest";
import type { HarnessStartup } from "@/hooks/useHosts";
import { startupMissingExecutableText, startupSourceText } from "./harnessStartupSource";

const HOST = "Example machine";

function startup(overrides: Partial<HarnessStartup>): HarnessStartup {
  return {
    command: "copilot",
    resolved_path: null,
    command_source: "default",
    arg_count: 0,
    ...overrides,
  };
}

describe("startupSourceText", () => {
  it("names COPILOT_CLI_PATH when the SDK runtime comes from the override", () => {
    const text = startupSourceText("copilot", HOST, startup({ command_source: "env" }));
    expect(text).toBe(`From COPILOT_CLI_PATH on ${HOST}.`);
  });

  it("says the SDK downloads its runtime when the default runtime is used", () => {
    const text = startupSourceText("copilot", HOST, startup({ command: "copilot" }));
    expect(text).toBe(
      `Default command on ${HOST}; the Copilot SDK downloads its runtime on first use.`,
    );
  });

  it("reports a missing SDK by its package name", () => {
    const text = startupSourceText("copilot", HOST, startup({ command: "microsoft-copilot-sdk" }));
    expect(text).toBe(`Copilot SDK is not installed on ${HOST}.`);
  });

  it("names the acp.agents entry for a configured Copilot CLI", () => {
    const text = startupSourceText(
      "acp:copilot-cli",
      HOST,
      startup({ command_source: "config", configured_command: "copilot --acp" }),
    );
    expect(text).toContain("acp.agents");
    expect(text).not.toContain("OMNIGENT_");
    expect(text).not.toContain("harness.acp:copilot-cli");
  });

  it("reports the default Copilot CLI command when no entry is configured", () => {
    const text = startupSourceText("acp:copilot-cli", HOST, startup({ command: "copilot" }));
    expect(text).toBe(`Default command on ${HOST}.`);
  });

  it("explains an unresolved SDK default runtime instead of reporting a missing executable", () => {
    expect(startupMissingExecutableText("copilot", startup({ command: "copilot" }))).toBe(
      "Resolved when the Copilot SDK starts its runtime.",
    );
    expect(
      startupMissingExecutableText("copilot", startup({ command: "microsoft-copilot-sdk" })),
    ).toBe("Executable not found.");
    expect(startupMissingExecutableText("acp:copilot-cli", startup({ command: "copilot" }))).toBe(
      "Executable not found.",
    );
  });

  it("keeps the native CLI wording for Claude and Codex", () => {
    expect(startupSourceText("claude-native", HOST, startup({ command_source: "env" }))).toBe(
      `From OMNIGENT_CLAUDE_PATH on ${HOST}.`,
    );
    expect(startupSourceText("codex-native", HOST, startup({ command_source: "config" }))).toBe(
      `From harness.codex-native in ~/.omnigent/config.yaml on ${HOST}.`,
    );
  });
});
