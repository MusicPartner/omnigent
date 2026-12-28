// Fork cases for copilot-native effort options, kept out of the upstream
// `HarnessConfigControls.test.tsx`.

import { describe, expect, it } from "vitest";

import { nativeEffortOptions } from "@/components/HarnessConfigControls";

describe("nativeEffortOptions for copilot-native", () => {
  const models = [
    {
      id: "auto",
      isDefault: true,
      supportedReasoningEfforts: [{ reasoningEffort: "low" }, { reasoningEffort: "high" }],
    },
    {
      id: "claude-opus-5",
      supportedReasoningEfforts: [
        { reasoningEffort: "medium" },
        { reasoningEffort: "high" },
        { reasoningEffort: "max" },
      ],
    },
    { id: "gpt-5-mini" },
  ];

  it("offers the picked model's own ladder", () => {
    expect(
      nativeEffortOptions("copilot-native", models, "claude-opus-5")?.map((o) => o.value),
    ).toEqual(["medium", "high", "max"]);
  });

  it("falls back to the default model's ladder and offers none for a model without one", () => {
    expect(nativeEffortOptions("copilot-native", models, null)?.map((o) => o.value)).toEqual([
      "low",
      "high",
    ]);
    expect(nativeEffortOptions("copilot-native", models, "gpt-5-mini")).toEqual([]);
  });
});
