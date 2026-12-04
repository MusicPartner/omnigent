import { describe, expect, it } from "vitest";

import type { AvailableAgent } from "@/hooks/useAvailableAgents";
import { partitionPickerEntries } from "@/lib/agentGrouping";
import { isPickerSdkHarnessAgent } from "@/lib/pickerSdkHarnesses";

function agent(name: string, harness: string | null, mine?: true): AvailableAgent {
  return { name, harness, ...(mine ? { mine } : {}) } as unknown as AvailableAgent;
}

describe("picker SDK harnesses", () => {
  it("recognises the built-in Copilot agent only", () => {
    expect(isPickerSdkHarnessAgent(agent("copilot", "copilot"))).toBe(true);
    expect(isPickerSdkHarnessAgent(agent("my-copilot", "copilot", true))).toBe(false);
    expect(isPickerSdkHarnessAgent(agent("debby", "claude-native"))).toBe(false);
    expect(isPickerSdkHarnessAgent(null)).toBe(false);
  });

  it("groups Copilot with the harnesses and keeps composed agents apart", () => {
    const { harnesses, agents } = partitionPickerEntries([
      agent("copilot", "copilot"),
      agent("polly", "polly"),
      agent("my-copilot", "copilot", true),
    ]);
    expect(harnesses.map((entry) => entry.name)).toEqual(["copilot"]);
    expect(agents.map((entry) => entry.name)).toEqual(["polly", "my-copilot"]);
  });
});
