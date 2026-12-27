// @vitest-environment node
// Fork case for the copilot-native wrapper, kept out of the upstream
// `nativeCodingAgents.test.ts`.
import { describe, expect, it } from "vitest";

import {
  isFullySupportedNativeCodingAgent,
  nativeCodingAgentForHarness,
} from "./nativeCodingAgents";

describe("nativeCodingAgentForHarness for copilot-native", () => {
  it("resolves copilot-native with a model picker but leaves the SDK copilot harness out", () => {
    const copilot = nativeCodingAgentForHarness("copilot-native");
    expect(copilot?.agentName).toBe("copilot-native-ui");
    expect(copilot?.capabilities).toEqual(["modelPicker"]);
    expect(nativeCodingAgentForHarness("native-copilot")).toBe(copilot);
    expect(nativeCodingAgentForHarness("github-copilot-native")).toBe(copilot);
    expect(
      isFullySupportedNativeCodingAgent({ name: "copilot-native-ui", harness: "copilot-native" }),
    ).toBe(false);
    // The in-process SDK harness is a brain harness, not a native CLI wrapper.
    expect(nativeCodingAgentForHarness("copilot")).toBeUndefined();
  });
});
