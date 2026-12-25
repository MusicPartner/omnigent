import { expect, it } from "vitest";
import { effortLevelsForConv } from "./composerCapabilities";
import { pickerHarnessEffortOptions } from "./pickerHarnessModels";
import { supportsEffortControl } from "./sessionCapabilities";

it("uses only the selected Copilot ACP model's advertised efforts", () => {
  const session = { harness: "acp:copilot-cli" };
  const family = "copilot-acp";
  const defaultRow = { id: "example-default", isDefault: true };
  const nextRow = { id: "example-next" };
  const medium = { reasoningEffort: "medium" };
  const low = { reasoningEffort: "low" };
  const initial = [{ ...defaultRow, supportedReasoningEfforts: [medium] }, nextRow];
  const switched = [defaultRow, { ...nextRow, supportedReasoningEfforts: [low] }];
  expect(supportsEffortControl(session, family)).toBe(true);
  expect(supportsEffortControl({ ...session, parentSessionId: "parent" }, family)).toBe(false);
  expect(pickerHarnessEffortOptions(family, initial).map(({ value }) => value)).toEqual(["medium"]);
  expect(pickerHarnessEffortOptions(family, initial, nextRow.id)).toEqual([]);
  expect(effortLevelsForConv(session, initial, defaultRow.id, family)).toEqual(["medium"]);
  expect(effortLevelsForConv(session, initial, nextRow.id, family)).toEqual([]);
  expect(effortLevelsForConv(session, switched, nextRow.id, family)).toEqual(["low"]);
  expect(effortLevelsForConv(session, switched, defaultRow.id, family)).toEqual([]);
});

it("keeps the effort control of a headless Copilot session", () => {
  const session = { harness: "copilot" };
  expect(supportsEffortControl(session, "copilot")).toBe(true);
  expect(effortLevelsForConv(session, [], null, "copilot")).toEqual([
    "low",
    "medium",
    "high",
    "xhigh",
  ]);
});
