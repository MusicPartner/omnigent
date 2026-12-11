// Fork cases for the terminal key payload, kept out of the upstream `TerminalSession.test.ts`.

import { describe, expect, it } from "vitest";
import { TERMINAL_ESCAPE, terminalKeyEventPayload } from "./TerminalSession";

describe("terminalKeyEventPayload Escape", () => {
  function keyEvent(init: KeyboardEventInit): KeyboardEvent {
    return new KeyboardEvent("keydown", init);
  }

  it.each([
    { name: "standard key", key: "Escape", keyCode: 0 },
    { name: "legacy key name", key: "Esc", keyCode: 0 },
    { name: "legacy keyCode", key: "", keyCode: 27 },
  ])("encodes Escape explicitly ($name)", ({ key, keyCode }) => {
    expect(terminalKeyEventPayload(keyEvent({ key, keyCode }))).toBe(TERMINAL_ESCAPE);
  });
});
