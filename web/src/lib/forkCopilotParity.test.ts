// @vitest-environment node
// Places that treat GitHub Copilot like Claude Code and Codex.

import { expect, it } from "vitest";
import { copilotHostMcpKey } from "@/hooks/forkHarnessInventory";
import { effortLevelsForConv } from "./composerCapabilities";
import { missingHarnessCredentialCopy } from "./harnessSetup";
import { isSessionStoppable } from "./sessionStop";
import type { NativeModelOption } from "./types";
import { IMPORT_SOURCES } from "@/pages/settings/search/catalog/import";

it("offers Stop for a Copilot terminal that was started from the command line", () => {
  const labels = { "omnigent.wrapper": "copilot-native-ui" };
  expect(isSessionStoppable({ labels, hostId: null, runnerId: null })).toBe(true);
});

it.each(["copilot", "copilot-native", "acp:copilot-cli"])("names what %s lacks", (harness) => {
  expect(missingHarnessCredentialCopy(harness, "GitHub Copilot", "laptop")).toBe(
    "No GitHub sign-in or token on laptop, so new sessions can’t use GitHub Copilot.",
  );
});

it.each([
  ["model-max", ["high", "max"]],
  ["model-silent", ["low", "medium", "high", "xhigh"]],
  ["model-unknown", ["low", "medium", "high", "xhigh"]],
])("offers an SDK chat the efforts of %s", (model, efforts) => {
  const models = [
    {
      id: "model-max",
      supportedReasoningEfforts: [{ reasoningEffort: "high" }, { reasoningEffort: "max" }],
    },
    { id: "model-silent" },
  ] as NativeModelOption[];
  expect(effortLevelsForConv({ harness: "copilot" }, models, model, "copilot")).toEqual(efforts);
});

it.each([
  ["copilot", "host_1", "copilot"],
  ["acp:copilot-cli", "host_1", "copilot"],
  // Without a known host there is no list to read.
  ["copilot", null, undefined],
  ["acp:other", "host_1", undefined],
  [null, "host_1", undefined],
])("lists the person's Copilot servers in /mcp: %s on %s", (harness, host, key) => {
  expect(copilotHostMcpKey(harness, host)).toBe(key);
});

it("offers the chats of GitHub Copilot for an import", () => {
  expect(IMPORT_SOURCES).toContainEqual({ value: "copilot", label: "GitHub Copilot" });
});
