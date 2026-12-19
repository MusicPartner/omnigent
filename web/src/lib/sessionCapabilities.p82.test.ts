import { expect, it, vi } from "vitest";
import { pickerHarnessEffortOptions } from "./pickerHarnessModels";
import { supportsEffortControl } from "./sessionCapabilities";

vi.mock(import("./forkHarnessRows"), async (importOriginal) => {
  const metadata = await importOriginal();
  return {
    ...metadata,
    FORK_ACP_EFFORT_LEVELS: { ...metadata.FORK_ACP_EFFORT_LEVELS, "example-acp": ["high"] },
  };
});

it.each([
  ["copilot-acp", ["none", "low", "medium", "high", "xhigh", "max"]],
  ["example-acp", ["high"]],
  ["custom-acp", []],
] as const)(
  "uses the declared effort ladder for %s in the picker and composer",
  (family, levels) => {
    expect(pickerHarnessEffortOptions(family).map(({ value }) => value)).toEqual(levels);
    expect(supportsEffortControl({}, family)).toBe(levels.length > 0);
  },
);
