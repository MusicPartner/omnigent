// @vitest-environment node
// One set of permission modes for each form of GitHub Copilot, wherever a mode is chosen or shown.
import { describe, expect, it } from "vitest";
import { identityPermissionModes } from "@/projectHome/FactoryIdentitySettings";
import {
  homeProjectFallbackMode,
  homeProjectLeadIssue,
} from "@/shell/newSessionHome/homeProjectLead";
import { copilotModeFromSession } from "./forkCopilotModes";
import {
  APPROVAL_SKIPPING_PERMISSION_MODES,
  nativeDefaultPermissionMode,
  nativePermissionOptions,
  permissionModeConcept,
} from "./nativeHarnessModes";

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
