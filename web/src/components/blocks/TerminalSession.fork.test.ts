// Fork cases for Escape in a terminal, kept out of the upstream `TerminalSession.test.ts`.

import { afterEach, describe, expect, it, vi } from "vitest";
import { TERMINAL_ESCAPE, TerminalSession, terminalKeyEventPayload } from "./TerminalSession";

describe("TerminalSession", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("forwards Escape from xterm as one raw terminal byte", () => {
    const sent: (string | Uint8Array)[] = [];
    let open = () => {};
    class FakeWebSocket {
      static OPEN = 1;
      readyState = 0;
      addEventListener(type: string, listener: () => void) {
        if (type === "open") open = listener;
      }
      send(data: string | Uint8Array) {
        sent.push(data);
      }
      close() {}
    }
    vi.stubGlobal("WebSocket", FakeWebSocket);
    vi.stubGlobal(
      "ResizeObserver",
      class {
        observe() {}
        disconnect() {}
      },
    );
    const container = document.createElement("div");
    document.body.appendChild(container);
    const session = new TerminalSession(container, "ws://localhost/attach", () => {}, false);
    // `send` drops input unless the socket reads as open.
    const socket = (session as unknown as { ws: FakeWebSocket }).ws;
    socket.readyState = FakeWebSocket.OPEN;
    open();
    const helper = container.querySelector<HTMLTextAreaElement>(".xterm-helper-textarea");
    expect(helper).not.toBeNull();

    helper?.dispatchEvent(
      new KeyboardEvent("keydown", {
        key: "Escape",
        code: "Escape",
        keyCode: 27,
        bubbles: true,
        cancelable: true,
      }),
    );

    expect(sent).toContainEqual(new Uint8Array([27]));
    session.dispose();
  });
});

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
