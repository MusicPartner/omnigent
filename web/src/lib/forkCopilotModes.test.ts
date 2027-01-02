// @vitest-environment node
// One set of permission modes for each form of GitHub Copilot, wherever a mode is chosen or shown.
import { describe, expect, it } from "vitest";
import { identityPermissionModes } from "@/projectHome/FactoryIdentitySettings";
import {
  homeProjectFallbackMode,
  homeProjectLeadIssue,
} from "@/shell/newSessionHome/homeProjectLead";
import { shouldShowPermissionModeControl } from "@/pages/ChatPage";
import {
  COPILOT_RUNNING_MODES,
  copilotModeFromSession,
  copilotTerminalEffort,
  forkedCopilotMode,
  permissionModeFromSession,
} from "./forkCopilotModes";
import {
  APPROVAL_SKIPPING_PERMISSION_MODES,
  nativeDefaultPermissionMode,
  nativePermissionOptions,
  permissionModeConcept,
} from "./nativeHarnessModes";
import {
  nextCycledPermissionMode,
  permissionChip,
  permissionChipKind,
} from "./permissionModeCycle";

describe("Copilot's permission modes", () => {
  it.each(["copilot-native", "copilot", "acp:copilot-cli", "acp:copilot-cli--review"])(
    "offers %s the same modes",
    (harness) => {
      const values = nativePermissionOptions(harness).map(({ value }) => value);
      expect(values).toEqual(["manual", "assisted", "plan", "allow-all"]);
      expect(values.filter((value) => APPROVAL_SKIPPING_PERMISSION_MODES.has(value))).toEqual([
        "allow-all",
      ]);
      expect(nativeDefaultPermissionMode(harness)).toBe("manual");
      expect(values.map((value) => permissionModeConcept(harness, value))).toEqual([
        "manual",
        "automatic",
        "read-only",
        "full-access",
      ]);
    },
  );

  it.each([
    ["its source's mode for the same agent", "assisted", true, "assisted"],
    ["Manual for another agent", "assisted", false, "manual"],
    ["Manual where the source has none", null, true, "manual"],
  ])("starts a fork in %s", (_case, stored, sameAgent, expected) => {
    const source = { labels: { "omnigent.copilot_permission_mode": stored } };
    expect(forkedCopilotMode(source, sameAgent)).toBe(expected);
  });

  it("offers another ACP agent none", () => {
    expect(nativePermissionOptions("acp:example")).toEqual([]);
  });

  it("lets a project's Lead run in the Copilot terminal, never in a mode that skips approval", () => {
    expect(
      homeProjectLeadIssue({
        harness: "copilot-native",
        agentName: "GitHub Copilot",
        permissionMode: undefined,
        modesSaved: true,
        roleModes: { "copilot-native": "manual" },
      }),
    ).toBeNull();
    expect(identityPermissionModes("copilot-native").map(({ value }) => value)).toEqual([
      "manual",
      "plan",
      "assisted",
    ]);
    expect(homeProjectFallbackMode("copilot-native", true)).toBe("assisted");
    expect(homeProjectFallbackMode("copilot-native", false)).toBe("manual");
  });

  it.each([
    ["manual", "agent", "manual"],
    ["assisted", undefined, "assisted"],
    ["manual", "plan", "plan"],
    ["allow-all", "plan", "allow-all"],
    [undefined, "plan", null],
  ])("reads %s and %s of a session as %s", (permission, execution, expected) => {
    const labels = {
      ...(permission ? { "omnigent.copilot_permission_mode": permission } : {}),
      ...(execution ? { "omnigent.copilot_execution_mode": execution } : {}),
    };
    expect(copilotModeFromSession({ labels })).toBe(expected);
  });
});

describe("the mode of a running chat", () => {
  const running = (harness: string, form: string | null) => ({
    harness,
    labels: {
      ...(form ? { "omnigent.unattended_harness": form } : {}),
      "omnigent.copilot_permission_mode": "assisted",
    },
  });

  it.each([
    ["copilot", "copilot", true],
    // The runner's name of every ACP agent; the label says which one it is.
    ["acp", "acp:copilot-cli", true],
    ["copilot-native", null, true],
    ["acp", null, false],
    ["acp:example", null, false],
    ["codex", null, false],
  ])("is offered for harness %s with form %s: %s", (harness, form, offered) => {
    const session = running(harness, form);
    expect(shouldShowPermissionModeControl(session)).toBe(offered);
    expect(permissionChipKind(session)).toBe(offered ? "copilot" : null);
    expect(permissionModeFromSession(session)).toBe(offered ? "assisted" : null);
  });

  it("shows the mode and the effort that the terminal reported", () => {
    const session = running("copilot-native", null);
    const labels = {
      ...session.labels,
      "omnigent.copilot_terminal_mode": "plan",
      "omnigent.copilot_terminal_effort": "high",
    };
    expect(permissionModeFromSession({ ...session, labels })).toBe("plan");
    expect(copilotTerminalEffort({ ...session, labels })).toBe("high");
    expect(copilotTerminalEffort(session)).toBeUndefined();
  });

  it("reads the display-only sub-agent mode without authoritative permission labels", () => {
    const child = {
      harness: "copilot-native",
      labels: { "omnigent.copilot_subagent_display_mode": "assisted" },
    };
    expect(permissionModeFromSession(child)).toBe("assisted");
  });

  it.each([
    ["agent", "assisted", "Assisted"],
    ["plan", "plan", "Plan"],
    ["autopilot", "assisted+autopilot", "Assisted · Autopilot"],
  ])("names the execution mode %s", (execution, mode, label) => {
    const session = running("copilot", "copilot");
    const labels = { ...session.labels, "omnigent.copilot_execution_mode": execution };
    expect(permissionModeFromSession({ ...session, labels })).toBe(mode);
    expect(permissionChip("copilot", mode, "").label).toBe(label);
    // What a goal asks for, until the server has confirmed it.
    expect(permissionChip("copilot", "autopilot", "").label).toBe("Autopilot");
  });

  it("shows Allow all with the reason why it cannot be picked, and Shift+Tab skips it", () => {
    const { options, label } = permissionChip("copilot", "allow-all", "");
    expect(label).toBe("Allow all");
    expect(options).toBe(COPILOT_RUNNING_MODES);
    expect(options.filter(({ disabled }) => disabled)).toMatchObject([
      {
        value: "allow-all",
        label: "Allow all",
        disabled: true,
        description: "Choose it when you start or fork a chat",
      },
    ]);
    const next = (mode: string) => nextCycledPermissionMode(options, mode);
    expect(["manual", "assisted", "plan", "allow-all"].map(next)).toEqual([
      "assisted",
      "plan",
      "manual",
      "manual",
    ]);
  });
});
