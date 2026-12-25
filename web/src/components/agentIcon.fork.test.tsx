import { describe, expect, it } from "vitest";
import { CopilotIcon } from "@/components/icons/CopilotIcon";
import { iconForAgent } from "./agentIcon";

describe("iconForAgent for Copilot", () => {
  it.each(["copilot-native", "copilot", "acp:copilot-cli"])(
    "%s shows the Copilot mark",
    (harness) => {
      expect(iconForAgent({ name: "some-agent", harness })).toBe(CopilotIcon);
    },
  );
});
