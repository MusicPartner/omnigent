// The real view and session against a fake socket: what the native Copilot terminal is told.

import { act, cleanup, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { writeTerminalThemeMode } from "@/lib/terminalThemePreferences";
import { TerminalView } from "./TerminalView";

const DARK = "\x1b[?997;1n";
const LIGHT = "\x1b[?997;2n";

class FakeWebSocket {
  static OPEN = 1;
  static instances: FakeWebSocket[] = [];
  readyState = 0;
  sent: (string | Uint8Array)[] = [];
  private listeners: Record<string, ((event: unknown) => void)[]> = {};

  constructor() {
    FakeWebSocket.instances.push(this);
  }

  addEventListener(type: string, listener: (event: unknown) => void) {
    (this.listeners[type] ??= []).push(listener);
  }

  send(data: string | Uint8Array) {
    this.sent.push(data);
  }

  close() {
    this.readyState = 3;
  }

  emit(type: string, event: unknown = {}) {
    act(() => {
      if (type === "open") this.readyState = FakeWebSocket.OPEN;
      for (const listener of this.listeners[type] ?? []) listener(event);
    });
  }

  output(text: string) {
    const bytes = new TextEncoder().encode(text);
    const data = new ArrayBuffer(bytes.length);
    new Uint8Array(data).set(bytes);
    this.emit("message", { data });
  }

  /** The colour-scheme reports sent as terminal input, oldest first. */
  reports(): string[] {
    return this.sent
      .filter((frame) => typeof frame !== "string")
      .map((frame) => new TextDecoder().decode(frame))
      .filter((input) => input.startsWith("\x1b[?997;"));
  }
}

async function attach(terminalId = "terminal_copilot_main", readOnly = false) {
  const onInput = vi.fn();
  render(
    <TerminalView
      sessionId="conv_abc"
      terminalId={terminalId}
      readOnly={readOnly}
      onInput={onInput}
    />,
  );
  await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
  const socket = FakeWebSocket.instances[0];
  socket.emit("open");
  return { socket, onInput };
}

/** Long enough for xterm to parse the output written to it. */
const parsed = () =>
  act(
    () =>
      new Promise<void>((resolve) => {
        setTimeout(resolve, 50);
      }),
  );

describe("native Copilot terminal colour scheme", () => {
  beforeEach(() => {
    localStorage.clear();
    FakeWebSocket.instances = [];
    vi.stubGlobal("WebSocket", FakeWebSocket);
    vi.stubGlobal(
      "ResizeObserver",
      class {
        observe() {}
        disconnect() {}
      },
    );
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it.each([
    ["light", LIGHT],
    ["dark", DARK],
  ] as const)("reports %s on connect, not as typing", async (mode, report) => {
    writeTerminalThemeMode(mode);
    const { socket, onInput } = await attach();
    expect(socket.reports()).toEqual([report]);
    expect(onInput).not.toHaveBeenCalled();
  });

  it("answers the CLI turning mode 2031 on, split over two chunks", async () => {
    writeTerminalThemeMode("light");
    const { socket } = await attach();
    socket.output("\x1b[?20");
    await parsed();
    expect(socket.reports()).toEqual([LIGHT]);
    socket.output("31h");
    await waitFor(() => expect(socket.reports()).toEqual([LIGHT, LIGHT]));
  });

  it("reports each change between light and dark", async () => {
    writeTerminalThemeMode("light");
    const { socket } = await attach();
    act(() => writeTerminalThemeMode("dark"));
    act(() => writeTerminalThemeMode("light"));
    expect(socket.reports()).toEqual([LIGHT, DARK, LIGHT]);
  });

  it("reports the mode of the moment again after a reconnect", async () => {
    writeTerminalThemeMode("light");
    const { socket } = await attach();
    socket.emit("close", { code: 1006, reason: "" });
    act(() => writeTerminalThemeMode("dark"));
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(2), { timeout: 3000 });
    FakeWebSocket.instances[1].emit("open");
    expect(FakeWebSocket.instances[1].reports()).toEqual([DARK]);
  });

  it.each([
    ["a read-only viewer", "terminal_copilot_main", true],
    ["another harness's terminal", "terminal_codex_main", false],
  ])("sends nothing from %s", async (_case, terminalId, readOnly) => {
    writeTerminalThemeMode("light");
    const { socket } = await attach(terminalId, readOnly);
    socket.output("\x1b[?2031h");
    await parsed();
    act(() => writeTerminalThemeMode("dark"));
    expect(socket.reports()).toEqual([]);
  });
});
