// The model control of a running native Copilot session: its list, its label and a refused change.
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useRef, useState } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import type * as AgentLabels from "@/lib/agentLabels";
import { forkTargetCarriesHistory } from "@/lib/forkHarness";
import type * as SessionsApi from "@/lib/sessionsApi";
import type { NativeModelOption, Session } from "@/lib/types";
import { useChatStore, type ConversationState } from "@/store/chatStore";
import { conversationRegistry } from "@/store/conversationRegistry";
import { SessionHarnessPicker } from "./SessionHarnessPicker";
import { useSessionPickerInputs } from "./sessionPickerInputs";
import { useSessionHarnessPickerProps } from "./useSessionHarnessPickerProps";

const api = vi.hoisted(() => ({ updateSession: vi.fn() }));
vi.mock("@/lib/sessionsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof SessionsApi>()),
  updateSession: api.updateSession,
}));

// The host's catalog, the one New Chat lists for native Copilot.
const hostProbe = vi.hoisted(() => ({ harness: "" }));
const HOST_MODELS: NativeModelOption[] = [
  {
    id: "model-large",
    displayName: "Large",
    isDefault: true,
    supportedReasoningEfforts: [{ reasoningEffort: "high" }],
  },
  { id: "model-small", displayName: "Small", supportedReasoningEfforts: [] },
];
vi.mock("@/hooks/useHosts", () => ({
  useHosts: () => ({ data: undefined }),
  useHostModelOptions: (_hostId: string | null, harness: string) => {
    hostProbe.harness = harness;
    return { data: harness === "copilot-native" ? HOST_MODELS : undefined };
  },
}));
vi.mock("@/lib/agentLabels", async (importOriginal) => ({
  ...(await importOriginal<typeof AgentLabels>()),
  useBrainHarnessLabels: () => ({}),
  useHarnessEffortFamilies: () => ({}),
  useAcpHarnessIds: () => new Set<string>(),
}));

const SESSION = {
  id: "copilot-session",
  harness: "copilot-native",
  labels: { "omnigent.wrapper": "copilot-native-ui" },
  agentName: "copilot-native-ui",
  hostId: "host-1",
  parentSessionId: null,
} as unknown as Session;

const initialState = useChatStore.getState();

beforeEach(() => {
  api.updateSession.mockImplementation(async (_id, change) => ({
    modelOverride: change.modelOverride ?? null,
    reasoningEffort: change.reasoningEffort ?? null,
  }));
});

afterEach(() => {
  cleanup();
  conversationRegistry.clear();
  useChatStore.setState(initialState, true);
  api.updateSession.mockReset();
});

function Picker() {
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const inputs = useSessionPickerInputs(SESSION.id, SESSION);
  const props = useSessionHarnessPickerProps({
    sessionId: SESSION.id,
    hostId: "host-1",
    inputs,
    agentName: SESSION.agentName,
    wrapperLabel: "copilot-native-ui",
    isNativeWrapper: true,
    runnerOnline: true,
    gates: {
      permissionLevel: null,
      readOnlyReason: null,
      sendDisabledReason: null,
      unreachable: false,
    },
  });
  return <SessionHarnessPicker {...props} busy={busy} busyRef={busyRef} setBusy={setBusy} />;
}

function openModels(state: Partial<ConversationState>) {
  const entry = conversationRegistry.acquire(SESSION.id);
  entry.setState({
    sessionHarness: "copilot-native",
    nativeVendorOwnsModel: true,
    ...state,
  });
  render(
    <TooltipProvider>
      <Picker />
    </TooltipProvider>,
  );
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });
  fireEvent.click(screen.getByTestId("composer-agent-edit"));
  return entry;
}

const row = (id: string) => screen.getByTestId(`composer-agent-model-${id}`);
const summary = () => screen.getByTestId("composer-agent-model-summary");

it("lists the host's models and offers neither an effort nor a reset", () => {
  openModels({ llmModel: "model-large", sessionReasoningEffort: "high" });

  expect(hostProbe.harness).toBe("copilot-native");
  expect(row("model-large")).toHaveTextContent("Large");
  expect(row("model-small")).toHaveTextContent("Small");
  expect(summary()).toHaveTextContent("Large");
  expect(screen.queryByTestId("composer-agent-effort-high")).toBeNull();
  expect(screen.queryByTestId("composer-agent-model-default")).toBeNull();
});

it.each([
  { name: "nothing reported yet", state: {}, shown: "Default", current: null },
  {
    name: "a model the list lacks",
    state: { llmModel: "model-other" },
    shown: "model-other",
    current: "model-other",
  },
  {
    name: "a pick ahead of the answering model",
    state: { sessionModelOverride: "model-small", llmModel: "model-large" },
    shown: "Small",
    current: null,
  },
])("names the current model: $name", ({ state, shown, current }) => {
  openModels(state);

  expect(summary()).toHaveTextContent(shown);
  const unknown = document.querySelector('[data-model-id="model-other"]');
  expect(unknown?.getAttribute("data-model-id") ?? null).toBe(current);
});

it("saves a pick and clears an effort the new model does not offer", async () => {
  const entry = openModels({ llmModel: "model-large", sessionReasoningEffort: "high" });

  await act(async () => fireEvent.click(row("model-small")));

  await waitFor(() => expect(entry.getState().sessionReasoningEffort).toBeNull());
  expect(api.updateSession).toHaveBeenNthCalledWith(1, SESSION.id, {
    modelOverride: "model-small",
  });
  expect(entry.getState().sessionModelOverride).toBe("model-small");
  expect(entry.getState().pendingModelChange).toBeNull();
});

it("goes back to the previous model when the change is refused", async () => {
  api.updateSession.mockRejectedValue(new Error("refused"));
  const entry = openModels({ sessionModelOverride: "model-large" });

  await act(async () => fireEvent.click(row("model-small")));

  await waitFor(() => expect(entry.getState().sessionModelOverride).toBe("model-large"));
  expect(screen.getByTestId("composer-config-gear")).toHaveTextContent("Large");
});

it("is a fork target that keeps the history", () => {
  expect(forkTargetCarriesHistory("copilot-native")).toBe(true);
});
