// "Run in background" of a GitHub Copilot chat: Ctrl+B and ⌘K, and over ACP the reason it can't.
import type * as RunnerHealthProviderModule from "@/hooks/RunnerHealthProvider";
import { cleanup, createEvent, fireEvent, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import * as sessionsApi from "@/lib/sessionsApi";
import { useChatStore } from "@/store/chatStore";
import { usePaletteCommandsStore } from "@/store/paletteCommands";
import { registeredPaletteCommands } from "@/test/paletteCommands";
import { renderWithQueryClient } from "@/test/renderWithQueryClient";
import { Composer } from "./ChatPage";

vi.mock("@/hooks/RunnerHealthProvider", async (importOriginal) => ({
  ...(await importOriginal<typeof RunnerHealthProviderModule>()),
  useSessionHostOnline: () => undefined,
}));

const SERVER = {
  ...FALLBACK_SERVER_INFO,
  session_event_types: ["run_in_background"],
  features: { quick_pick_palette: true },
};

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}", { status: 404 })),
  );
});

afterEach(() => {
  cleanup();
  usePaletteCommandsStore.setState({ groups: {} });
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function open(harness: string, isWorking: boolean) {
  useChatStore.setState({
    conversationId: "conv_background",
    sessionHarness: harness,
    sessionStatus: isWorking ? "running" : "idle",
  });
  const move = vi.spyOn(sessionsApi, "runInBackground").mockResolvedValue({ queued: false });
  renderWithQueryClient(
    <CapabilitiesProvider info={SERVER}>
      <MemoryRouter>
        <TooltipProvider>
          <Composer
            status={isWorking ? "streaming" : "idle"}
            isWorking={isWorking}
            disabled={false}
            onSend={vi.fn()}
            onNewSession={vi.fn()}
            onStop={vi.fn()}
            agents={undefined}
            selectedAgentId={null}
            permissionLevel={null}
            readOnlyReason={null}
            sendDisabledReason={null}
            effortLevels={[]}
            showEffort={false}
            showModels={false}
            modelPickerKind={null}
            codexModelOptions={[]}
            showCodexPlanMode={false}
          />
        </TooltipProvider>
      </MemoryRouter>
    </CapabilitiesProvider>,
  );
  const input = screen.getByLabelText("Message the agent");
  const pressed = createEvent.keyDown(input, { key: "b", code: "KeyB", ctrlKey: true });
  fireEvent(input, pressed);
  return { move, claimed: pressed.defaultPrevented, availability: availabilityNow() };
}

function availabilityNow() {
  return registeredPaletteCommands().find((each) => each.label === "Run in background")
    ?.availability;
}

describe("Run in background", () => {
  it.each(["copilot-native", "copilot"])("moves the command of a working %s chat", (harness) => {
    const { move, claimed, availability } = open(harness, true);
    expect(claimed).toBe(true);
    expect(move).toHaveBeenCalledExactlyOnceWith("conv_background");
    expect(availability?.available ?? true).toBe(true);
  });

  it.each([
    ["acp:copilot-cli", true, true],
    ["acp:copilot-cli", false, false],
    ["acp:another-agent", true, false],
    ["copilot", false, false],
  ])("leaves the key alone for %s, working: %s", (harness, isWorking, saysWhy) => {
    const { move, claimed, availability } = open(harness, isWorking);
    expect(claimed).toBe(false);
    expect(move).not.toHaveBeenCalled();
    expect(availability?.available).toBe(false);
    expect(JSON.stringify(availability).includes("over ACP")).toBe(saysWhy);
  });

  it("finds Copilot behind a session that only says ACP", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: RequestInfo | URL) =>
        String(url).endsWith("/agent")
          ? Response.json({ id: "ag_1", name: "copilot", harness: "acp:copilot-cli" })
          : new Response("{}", { status: 404 }),
      ),
    );
    expect(JSON.stringify(open("acp", true).availability)).not.toContain("over ACP");
    await waitFor(() => expect(JSON.stringify(availabilityNow())).toContain("over ACP"));
  });
});
