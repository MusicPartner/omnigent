// The model and effort controls of a running native Copilot session: lists, label and notices.
import { QueryClient } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useRef, useState } from "react";
import { toast } from "sonner";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import type * as AgentLabels from "@/lib/agentLabels";
import { updateSession } from "@/lib/forkCopilotNativeModel";
import type * as Identity from "@/lib/identity";
import { forkTargetCarriesHistory } from "@/lib/forkHarness";
import type * as SessionsApi from "@/lib/sessionsApi";
import type { NativeModelOption, Session } from "@/lib/types";
import { initChatStore, useChatStore, type ConversationState } from "@/store/chatStore";
import { conversationRegistry } from "@/store/conversationRegistry";
import { SessionHarnessPicker } from "./SessionHarnessPicker";
import { useSessionPickerInputs } from "./sessionPickerInputs";
import { useSessionHarnessPickerProps } from "./useSessionHarnessPickerProps";

const api = vi.hoisted(() => ({ updateSession: vi.fn(), authenticatedFetch: vi.fn() }));
vi.mock("@/lib/identity", async (importOriginal) => ({
  ...(await importOriginal<typeof Identity>()),
  authenticatedFetch: api.authenticatedFetch,
}));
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
    supportedReasoningEfforts: [{ reasoningEffort: "low" }, { reasoningEffort: "high" }],
  },
  { id: "model-small", displayName: "Small", supportedReasoningEfforts: [] },
  {
    id: "model-mini",
    displayName: "Mini",
    supportedReasoningEfforts: [{ reasoningEffort: "low" }],
  },
  {
    id: "model-max",
    displayName: "Max",
    supportedReasoningEfforts: [{ reasoningEffort: "low" }, { reasoningEffort: "high" }],
  },
];
vi.mock("@/hooks/useHosts", () => ({
  useHosts: () => ({ data: undefined }),
  useHostModelOptions: (_hostId: string | null, harness: string) => {
    hostProbe.harness = harness;
    return { data: harness === "copilot-native" ? HOST_MODELS : undefined };
  },
}));
const viewport = vi.hoisted(() => ({ phone: false }));
vi.mock("@/hooks/useIsMobileViewport", () => ({ useIsMobileViewport: () => viewport.phone }));
// What `/v1/harnesses` declares; an older server declares nothing for native Copilot.
const catalog = vi.hoisted(() => ({ effortFamilies: {} as Record<string, string> }));
vi.mock("@/lib/agentLabels", async (importOriginal) => ({
  ...(await importOriginal<typeof AgentLabels>()),
  useBrainHarnessLabels: () => ({}),
  useHarnessEffortFamilies: () => catalog.effortFamilies,
  useAcpHarnessIds: () => new Set<string>(),
  // Never answers: only a session whose catalog is cached may wait on it.
  fetchHarnessCatalog: () => new Promise(() => {}),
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

// The session as the server holds it; each save answers with all of it.
let saved: Partial<Session>;

beforeEach(() => {
  catalog.effortFamilies = { "copilot-native": "copilot-acp" };
  viewport.phone = false;
  saved = { harness: "copilot-native", hostId: "host-1", codexModelOptions: HOST_MODELS };
  api.updateSession.mockImplementation(async (_id, change) => ({
    ...Object.assign(saved, change),
  }));
});

afterEach(() => {
  cleanup();
  conversationRegistry.clear();
  useChatStore.setState(initialState, true);
  api.updateSession.mockReset();
  api.authenticatedFetch.mockReset();
  vi.restoreAllMocks();
});

function Picker({
  sessionId,
  terminalEffort,
}: {
  sessionId: string | undefined;
  terminalEffort?: string;
}) {
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const inputs = useSessionPickerInputs(sessionId, SESSION);
  const props = useSessionHarnessPickerProps({
    sessionId,
    hostId: "host-1",
    inputs,
    agentName: SESSION.agentName,
    wrapperLabel: "copilot-native-ui",
    isNativeWrapper: true,
    runnerOnline: true,
    terminalEffort,
    gates: {
      permissionLevel: null,
      readOnlyReason: null,
      sendDisabledReason: null,
      unreachable: false,
    },
  });
  return <SessionHarnessPicker {...props} busy={busy} busyRef={busyRef} setBusy={setBusy} />;
}

function renderPicker(
  state: Partial<ConversationState>,
  sessionId: string | undefined,
  terminalEffort?: string,
) {
  const client = new QueryClient();
  client.setQueryData(["session", SESSION.id], SESSION);
  client.setQueryData(["harness-labels"], { effortFamilies: catalog.effortFamilies });
  initChatStore(client);
  const entry = conversationRegistry.acquire(SESSION.id);
  entry.setState({ sessionHarness: "copilot-native", nativeVendorOwnsModel: true, ...state });
  render(
    <TooltipProvider>
      <Picker sessionId={sessionId} terminalEffort={terminalEffort} />
    </TooltipProvider>,
  );
  return entry;
}

function openModels(state: Partial<ConversationState>) {
  const entry = renderPicker(state, SESSION.id);
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });
  fireEvent.click(screen.getByTestId("composer-agent-edit"));
  return entry;
}

const row = (id: string) => screen.getByTestId(`composer-agent-model-${id}`);
const effortRow = (level: string) => screen.getByTestId(`composer-agent-effort-${level}`);
const efforts = () => screen.queryByTestId("composer-agent-efforts")?.textContent ?? null;
const summary = () => screen.getByTestId("composer-agent-model-summary");
const chip = () => screen.getByTestId("composer-config-gear");
// The effort section's heading and the line under it.
const NEXT_START = "EffortApplies after you restart the session";

it("lists the host's models and offers the effort for the next start, never as current", () => {
  openModels({ llmModel: "model-large", sessionReasoningEffort: "high" });

  expect(hostProbe.harness).toBe("copilot-native");
  expect(row("model-large")).toHaveTextContent("Large");
  expect(row("model-small")).toHaveTextContent("Small");
  expect(efforts()).toBe(`${NEXT_START}LowHigh`);
  expect(effortRow("high")).toHaveAttribute("aria-checked", "true");
  expect(chip()).toHaveTextContent("Large");
  expect(chip()).not.toHaveTextContent("High");
  expect(screen.queryByTestId("composer-agent-model-default")).toBeNull();
});

it.each([
  ["the phone's settings page", true],
  ["the desktop's menu", false],
])("raises the height cap for %s: %s", (_name, phone) => {
  viewport.phone = phone;
  openModels({ llmModel: "model-large" });

  expect(screen.getByTestId("composer-agent-menu").className.includes("70vh")).toBe(phone);
});

it("shows the effort that the terminal reported, not the one picked for the next start", () => {
  renderPicker({ llmModel: "model-large", sessionReasoningEffort: "low" }, SESSION.id, "high");

  expect(chip()).toHaveTextContent("LargeHigh");
});

it("offers no effort where the server declares none for native Copilot", () => {
  catalog.effortFamilies = {};
  openModels({ llmModel: "model-large" });

  expect(efforts()).toBeNull();
});

it.each([
  {
    name: "nothing reported yet",
    state: {},
    shown: "Default",
    onChip: "GitHub Copilot",
    checked: null,
    levels: "LowHigh",
  },
  {
    name: "a pick before the first answer",
    state: { sessionModelOverride: "model-mini" },
    shown: "Mini",
    checked: "model-mini",
    levels: "Low",
  },
  {
    name: "a model the list lacks",
    state: { llmModel: "model-other" },
    shown: "model-other",
    checked: "model-other",
    levels: null,
  },
  {
    name: "another model than the pick answers",
    state: { sessionModelOverride: "model-mini", llmModel: "model-large" },
    shown: "Large",
    checked: "model-mini",
    levels: "Low",
  },
])("labels the answering model and checks the pick: $name", (current) => {
  const { state, shown, onChip = shown, checked, levels } = current;
  openModels(state);

  expect(summary()).toHaveTextContent(shown);
  expect(chip()).toHaveTextContent(onChip);
  const marked = document.querySelector('[data-model-id][aria-checked="true"]');
  expect(marked?.getAttribute("data-model-id") ?? null).toBe(checked);
  // The next start launches the picked model, so its levels are the ones offered.
  expect(efforts()).toBe(levels && `${NEXT_START}${levels}`);
});

it.each([
  {
    pick: () => row("model-mini"),
    change: { modelOverride: "model-mini" },
    notice: "GitHub Copilot uses Mini from your next message.",
  },
  {
    pick: () => effortRow("high"),
    change: { reasoningEffort: "high" },
    notice: "GitHub Copilot uses High effort after you restart the session.",
  },
])("saves a pick and says when it applies: $notice", async ({ pick, change, notice }) => {
  const info = vi.spyOn(toast, "info");
  const entry = openModels({ llmModel: "model-large" });

  await act(async () => fireEvent.click(pick()));

  await waitFor(() => expect(info).toHaveBeenCalledWith(expect.stringContaining(notice)));
  expect(info).toHaveBeenCalledTimes(1);
  expect(api.updateSession).toHaveBeenCalledWith(SESSION.id, change);
  expect(chip()).toHaveTextContent("Large");
  // A pending change would hold back the message that is to carry it.
  expect(entry.getState().pendingModelChange).toBeNull();
});

// On a connection the terminal has no `/model`: a new model waits for the next start.
it.each<{ labels: Record<string, string>; restart: boolean }>([
  { labels: { "omnigent.project_connection": "copilot+isolated" }, restart: false },
  {
    labels: {
      "omnigent.project_connection": "copilot+isolated",
      "omnigent.managed_connection": "connection-1",
    },
    restart: true,
  },
])("says whether the model needs a restart: $restart", async ({ labels, restart }) => {
  const info = vi.spyOn(toast, "info");
  saved.labels = labels;

  await updateSession(SESSION.id, { modelOverride: "model-mini" });

  const when = restart ? "after you restart the session" : "from your next message";
  await waitFor(() => expect(info).toHaveBeenCalledWith(`GitHub Copilot uses Mini ${when}.`));
});

const cleared = [SESSION.id, { reasoningEffort: null }] as const;

it.each([
  { by: "the picker", pick: () => act(async () => fireEvent.click(row("model-small"))) },
  {
    by: "the /model command",
    pick: () => act(async () => void (await useChatStore.getState().setModel("model-small"))),
  },
])("clears a saved effort that the model picked by $by does not offer", async ({ pick }) => {
  saved.reasoningEffort = "high";
  useChatStore.setState({ conversationId: SESSION.id });
  const entry = openModels({ llmModel: "model-large", sessionReasoningEffort: "high" });

  await pick();

  await waitFor(() => expect(entry.getState().sessionReasoningEffort).toBeNull());
  expect(api.updateSession).toHaveBeenCalledWith(...cleared);
});

it.each([
  { name: "the model offers it", session: {}, model: "model-max", clears: false },
  { name: "the model lacks it", session: {}, model: "model-mini", clears: true },
  { name: "another harness", session: { harness: "codex-native" }, model: "model-small" },
  { name: "the host lists the models", session: { codexModelOptions: [] }, clears: true },
  { name: "no list to judge by", session: { codexModelOptions: [], hostId: null } },
])("keeps a typed pick's effort only where it may: $name", async (current) => {
  const { session, model = "model-small", clears = false } = current;
  api.authenticatedFetch.mockResolvedValue(Response.json({ models: HOST_MODELS }));
  Object.assign(saved, { reasoningEffort: "high" }, session);
  renderPicker({ sessionReasoningEffort: "high" }, SESSION.id);

  await act(async () => void (await updateSession(SESSION.id, { modelOverride: model })));

  expect(api.updateSession).toHaveBeenCalledTimes(clears ? 2 : 1);
});

it("leaves the effort to the newer of two model picks", async () => {
  saved.reasoningEffort = "high";
  const answers: (() => void)[] = [];
  api.updateSession.mockImplementation(
    (_id, change) =>
      new Promise((resolve) => {
        answers.push(() => resolve({ ...saved, ...change }));
      }),
  );
  renderPicker({ sessionReasoningEffort: "high" }, SESSION.id);
  const info = vi.spyOn(toast, "info");

  const older = updateSession(SESSION.id, { modelOverride: "model-small" });
  const newer = updateSession(SESSION.id, { modelOverride: "model-max" });
  await act(async () => answers.forEach((answer) => answer()));
  await Promise.all([older, newer]);

  expect(api.updateSession).toHaveBeenCalledTimes(2);
  // Only the pick that stands is announced.
  await waitFor(() => expect(info).toHaveBeenCalledTimes(1));
  expect(info).toHaveBeenCalledWith(expect.stringContaining("Max"));
});

it.each([
  {
    newer: "an effort pick",
    pick: () => useChatStore.getState().setEffort("low", SESSION.id),
    lookups: 1,
    left: "low",
  },
  {
    newer: "a model pick",
    pick: () => useChatStore.getState().setModel("model-max", { sessionId: SESSION.id }),
    lookups: 2,
    left: "high",
  },
])("does not clear once $newer arrives while the host lists its models", async (current) => {
  const { pick, lookups, left } = current;
  Object.assign(saved, { reasoningEffort: "high", codexModelOptions: [] });
  const answers: (() => void)[] = [];
  api.authenticatedFetch.mockImplementation(
    () =>
      new Promise((resolve) => {
        answers.push(() => resolve(Response.json({ models: HOST_MODELS })));
      }),
  );
  const entry = renderPicker({ sessionReasoningEffort: "high" }, SESSION.id);

  const older = useChatStore.getState().setModel("model-mini", { sessionId: SESSION.id });
  await waitFor(() => expect(answers).toHaveLength(1));
  const newer = pick();
  await waitFor(() => expect(answers).toHaveLength(lookups));
  await waitFor(() => expect(api.updateSession).toHaveBeenCalledTimes(2));
  await act(async () => {
    answers.forEach((answer) => answer());
    await Promise.all([older, newer]);
  });

  expect(api.updateSession).not.toHaveBeenCalledWith(...cleared);
  expect(entry.getState().sessionReasoningEffort).toBe(left);
  expect(saved.reasoningEffort).toBe(left);
});

it.each(["claude-native", "codex-native"])(
  "saves the effort of %s without waiting for the harness catalog",
  async (harness) => {
    const client = new QueryClient();
    const wrapper = harness === "codex-native" ? "codex-native-ui" : "claude-code-native-ui";
    client.setQueryData(["session", SESSION.id], {
      ...SESSION,
      harness,
      labels: { "omnigent.wrapper": wrapper },
    });
    initChatStore(client);
    conversationRegistry.acquire(SESSION.id);

    void useChatStore.getState().setEffort("high", SESSION.id);

    await waitFor(() =>
      expect(api.updateSession).toHaveBeenCalledWith(SESSION.id, { reasoningEffort: "high" }),
    );
  },
);

it("names the row of a picked model the list lacks after the pick", () => {
  openModels({ sessionModelOverride: "model-gone", llmModel: "model-large" });

  const marked = document.querySelector('[data-model-id="model-gone"]');
  expect(marked).toHaveTextContent("model-gone (current)");
  expect(marked).toHaveAttribute("aria-checked", "true");
});

it.each([["--effort", "low"], ["--reasoning-effort=low"]])(
  "promises no effort to a session started with its own: %s",
  async (...terminalLaunchArgs) => {
    const info = vi.spyOn(toast, "info");
    saved.terminalLaunchArgs = terminalLaunchArgs;

    await updateSession(SESSION.id, { reasoningEffort: "high" });

    expect(info).toHaveBeenCalledWith("This session keeps the effort it was started with.");
  },
);

it("keeps a staged effort while cycling to another model that offers it", async () => {
  useChatStore.setState({ conversationId: SESSION.id });
  renderPicker({ sessionModelOverride: "model-mini" }, undefined);
  const press = (code: string) =>
    act(() => void fireEvent.keyDown(window, { code, ctrlKey: true, altKey: true }));

  press("KeyM");
  press("KeyE");
  press("KeyE");
  expect(effortRow("high")).toHaveAttribute("aria-checked", "true");
  press("KeyM");

  // The preview applies itself after two seconds.
  await waitFor(
    () => expect(api.updateSession).toHaveBeenCalledWith(SESSION.id, { reasoningEffort: "high" }),
    { timeout: 4_000 },
  );
});

it("cycles the efforts of the model being staged", () => {
  useChatStore.setState({ conversationId: SESSION.id });
  renderPicker({ sessionModelOverride: "model-large" }, undefined);
  const press = (code: string) =>
    act(() => void fireEvent.keyDown(window, { code, ctrlKey: true, altKey: true }));

  press("KeyM");
  press("KeyM");
  press("KeyE");

  expect(effortRow("low")).toHaveAttribute("aria-checked", "true");
  expect(screen.queryByTestId("composer-agent-effort-high")).toBeNull();
});

it("goes back to the previous model, without a notice, when the change is refused", async () => {
  const info = vi.spyOn(toast, "info");
  api.updateSession.mockRejectedValue(new Error("refused"));
  const entry = openModels({ sessionModelOverride: "model-large" });

  await act(async () => fireEvent.click(row("model-small")));

  await waitFor(() => expect(entry.getState().sessionModelOverride).toBe("model-large"));
  expect(chip()).toHaveTextContent("Large");
  expect(info).not.toHaveBeenCalled();
});

it("is a fork target that keeps the history", () => {
  expect(forkTargetCarriesHistory("copilot-native")).toBe(true);
});
