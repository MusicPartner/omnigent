// Which model and effort New Chat starts GitHub Copilot's terminal with, and how it sums them up.
import { renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useHostModelOptions } from "@/hooks/useHosts";
import type { NativeModelOption } from "@/lib/types";
import {
  copilotSummaryRows,
  listedCopilotModel,
  offeredCopilotEffort,
  useNewChatCopilotModels,
} from "./forkCopilotNewChat";

vi.mock("@/hooks/useHosts", () => ({ useHostModelOptions: vi.fn() }));

const model = (id: string, efforts: string[], isDefault = false): NativeModelOption => ({
  id,
  model: id,
  displayName: `Model ${id}`,
  isDefault,
  supportedReasoningEfforts: efforts.map((reasoningEffort) => ({ reasoningEffort })),
});
const OPTIONS = [model("small", ["low"], true), model("large", ["low", "high"])];

describe("the model and effort New Chat starts with", () => {
  it.each([
    ["large", "large"],
    ["retired", ""],
    [null, ""],
    [undefined, ""],
  ])("reads a remembered model %s as %j", (stored, expected) => {
    expect(listedCopilotModel(OPTIONS, stored)).toBe(expected);
  });

  it.each([
    ["large", "high", "high"],
    ["small", "high", ""],
    ["", "low", "low"],
    ["", "high", ""],
    ["large", "", ""],
    ["large", undefined, ""],
  ])("for model %j keeps effort %j as %j", (picked, effort, expected) => {
    expect(offeredCopilotEffort(OPTIONS, picked, effort)).toBe(expected);
  });

  it("names the default model, and an effort only when one is picked", () => {
    const [modelRow] = copilotSummaryRows(OPTIONS, "large", "");
    expect(copilotSummaryRows(OPTIONS, "large", "")).toHaveLength(1);
    expect(modelRow).toEqual({ label: "Model", value: "Model large" });
    expect(copilotSummaryRows(OPTIONS, "", "low").map(({ label }) => label)).toEqual([
      "Model",
      "Effort",
    ]);
    expect(copilotSummaryRows(OPTIONS, "", "low")[0].value).toContain("Model small");
  });
});

describe("useNewChatCopilotModels", () => {
  const account = [model("account", [])];
  const project = [model("project", [])];
  const sandbox = [model("sandbox", [])];
  const acp = [model("acp", [])];
  const failure = new Error("no catalog");

  beforeEach(() => {
    vi.mocked(useHostModelOptions).mockReturnValue({
      data: account,
      isLoading: true,
      error: failure,
    } as unknown as ReturnType<typeof useHostModelOptions>);
  });

  const read = (
    selected: string | null,
    { copilot, sandboxSelected = false }: { copilot?: typeof project; sandboxSelected?: boolean },
  ) =>
    renderHook(() =>
      useNewChatCopilotModels(
        selected,
        { copilot, models: acp, loading: false },
        { hostId: "host", enabled: true, sandboxSelected, sandboxCatalog: sandbox },
      ),
    ).result.current;

  it.each([
    ["the account's", {}, account],
    ["the sandbox's", { sandboxSelected: true }, sandbox],
    ["the project connection's", { sandboxSelected: true, copilot: project }, project],
  ])("offers %s models", (_case, source, expected) => {
    expect(read("copilot-native", source)).toMatchObject({
      options: expected,
      models: expected,
      selectedOptions: expected,
      hostOptions: account,
      loading: true,
      error: failure,
    });
  });

  it("leaves another agent its own catalog", () => {
    expect(read(null, {})).toMatchObject({
      options: account,
      models: acp,
      selectedOptions: [],
      loading: false,
      error: null,
    });
    expect(useHostModelOptions).toHaveBeenLastCalledWith("host", "copilot-native", true, {
      poll: false,
    });
  });
});
