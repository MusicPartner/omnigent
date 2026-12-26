import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { iconForAgent } from "./agentIcon";

vi.mock("@/components/icons/CopilotIcon", () => ({
  CopilotIcon: () => <svg data-icon="copilot" />,
}));

afterEach(cleanup);

describe("iconForAgent for Copilot", () => {
  it.each(["copilot-native", "copilot", "acp:copilot-cli"])(
    "%s shows the Copilot mark",
    (harness) => {
      const Icon = iconForAgent({ name: "some-agent", harness });
      const { container } = render(<Icon />);
      expect(container.querySelector("[data-icon]")).toHaveAttribute("data-icon", "copilot");
    },
  );
});
