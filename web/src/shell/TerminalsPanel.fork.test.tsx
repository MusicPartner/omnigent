// Fork cases for Escape inside a terminal, kept out of the upstream `TerminalsPanel.test.tsx`.

import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type * as UseTerminalsModule from "@/hooks/useTerminals";
import { TerminalsPanel } from "./TerminalsPanel";

vi.mock("@/components/blocks/TerminalView", () => ({
  TerminalView: () => <div className="xterm" data-testid="xterm-surface" />,
}));
vi.mock("@/hooks/useTerminals", async (importOriginal) => {
  const list = {
    terminals: [{ id: "terminal_main", name: "main", session: "s1", running: true }],
    isLoading: false,
    error: null,
  };
  return {
    ...(await importOriginal<typeof UseTerminalsModule>()),
    useTerminals: () => list,
  };
});
// Needs a QueryClient and is not under test here.
vi.mock("./NewTerminalButton", () => ({ NewTerminalButton: () => null }));

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("TerminalsPanel navigation", () => {
  it("leaves Escape to a focused terminal instead of closing the panel", async () => {
    const onClose = vi.fn();
    render(
      <TerminalsPanel
        open
        conversationId="conv_terminal"
        initialTerminalKey="terminal:terminal_main"
        onClose={onClose}
      />,
    );

    await act(async () => {
      vi.advanceTimersByTime(180);
    });

    fireEvent.keyDown(screen.getByTestId("xterm-surface"), { key: "Escape" });
    expect(onClose).not.toHaveBeenCalled();

    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalledOnce();
  });
});
