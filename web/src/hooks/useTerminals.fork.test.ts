import { expect, it } from "vitest";
import { isAgentTerminalKey } from "./useTerminals";

it("opens native Copilot's pane as the agent terminal, not as a user shell", () => {
  expect(isAgentTerminalKey("terminal:terminal_copilot_main")).toBe(true);
});
