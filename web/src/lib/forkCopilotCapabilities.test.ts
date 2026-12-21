import { describe, expect, it } from "vitest";
import {
  appliedModesText,
  COPILOT_CAPABILITIES_LABEL,
  copilotCapabilities,
  filterOffered,
} from "./forkCopilotCapabilities";

const label = JSON.stringify({
  backend: "acp",
  permission: ["manual", "assisted", "allow-all"],
  execution: ["agent", "plan"],
  applied: ["assisted", "plan"],
});
const options = [
  { value: "agent", label: "Agent" },
  { value: "plan", label: "Plan" },
  { value: "autopilot", label: "Autopilot" },
];

describe("Copilot session capabilities", () => {
  it("offers only the modes the session reported and shows what it applied", () => {
    const record = copilotCapabilities({ [COPILOT_CAPABILITIES_LABEL]: label });
    expect(filterOffered(options, record?.execution).map((o) => o.value)).toEqual([
      "agent",
      "plan",
    ]);
    expect(appliedModesText(record)).toBe("assisted · plan");
  });

  it.each<Record<string, string> | undefined>([
    undefined,
    {},
    { [COPILOT_CAPABILITIES_LABEL]: "not json" },
  ])("keeps every option for a session that reported nothing (%j)", (labels) => {
    const record = copilotCapabilities(labels);
    expect(record).toBeNull();
    expect(filterOffered(options, record?.execution)).toHaveLength(3);
    expect(appliedModesText(record)).toBeNull();
  });
});
