import { describe, expect, it, vi } from "vitest";

import type { AvailableAgent } from "@/hooks/useAvailableAgents";
import {
  fetchAcpModelOptions,
  isPickerModelHarnessAgent,
  pickerHarnessEffortOptions,
  pickerHarnessModelOverride,
  pickerHarnessModelSummary,
  pickerModelHarness,
} from "@/lib/pickerHarnessModels";
import type { NativeModelOption } from "@/lib/types";

const fetchMock = vi.hoisted(() => vi.fn());
vi.mock("@/lib/identity", () => ({ authenticatedFetch: fetchMock }));

function agent(harness: string | null, mine?: true): AvailableAgent {
  return { name: "x", harness, ...(mine ? { mine } : {}) } as unknown as AvailableAgent;
}

const models = [
  { id: "auto", displayName: "auto", isDefault: true },
  { id: "gpt-5", displayName: "GPT-5" },
] as NativeModelOption[];

describe("picker harness models", () => {
  it("loads host models for built-in SDK and ACP harness entries only", () => {
    expect(pickerModelHarness(agent("copilot"))).toBe("copilot");
    expect(pickerModelHarness(agent("acp:copilot-cli"))).toBe("acp:copilot-cli");
    expect(pickerModelHarness(agent("acp:copilot-cli", true))).toBeNull();
    expect(pickerModelHarness(agent("copilot", true))).toBeNull();
    expect(pickerModelHarness(agent("claude-native"))).toBeNull();
    expect(pickerModelHarness(null)).toBeNull();
  });

  it("suppresses the Agent SDK switcher for built-in SDK entries only", () => {
    expect(isPickerModelHarnessAgent(agent("copilot"))).toBe(true);
    expect(isPickerModelHarnessAgent(agent("codex"))).toBe(false);
  });

  it("labels the pill with the picked or default model", () => {
    expect(pickerHarnessModelSummary(models, "gpt-5")).toBe("GPT-5");
    expect(pickerHarnessModelSummary(models, "")).toBe("auto");
    expect(pickerHarnessModelSummary([], "")).toBe("Default");
  });

  it("sends only a picked model that the catalog still offers", () => {
    expect(pickerHarnessModelOverride(agent("copilot"), models, "gpt-5")).toBe("gpt-5");
    expect(pickerHarnessModelOverride(agent("copilot"), models, "")).toBeNull();
    expect(pickerHarnessModelOverride(agent("copilot"), models, "stale")).toBeNull();
    expect(pickerHarnessModelOverride(agent("copilot"), [], "gpt-5")).toBeNull();
    expect(pickerHarnessModelOverride(agent("claude-native"), models, "gpt-5")).toBeNull();
  });

  it("offers no effort without a declared family", () => {
    expect(pickerHarnessEffortOptions(undefined)).toEqual([]);
    expect(pickerHarnessEffortOptions("openai").length).toBeGreaterThan(0);
  });
});

describe("ACP model options", () => {
  it("asks the slug-keeping route, since the generic route drops the agent slug", async () => {
    const rows = [{ id: "auto", model: "auto", displayName: "Auto", isDefault: true }];
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ models: rows })));

    await expect(fetchAcpModelOptions("host 1", "copilot-cli")).resolves.toEqual(rows);
    expect(fetchMock).toHaveBeenCalledWith("/v1/hosts/host%201/acp-model-options/copilot-cli");
  });

  it("fails on an error status so the picker falls back", async () => {
    fetchMock.mockResolvedValueOnce(new Response("{}", { status: 502, statusText: "Bad Gateway" }));

    await expect(fetchAcpModelOptions("h", "copilot-cli")).rejects.toThrow("502");
  });
});
