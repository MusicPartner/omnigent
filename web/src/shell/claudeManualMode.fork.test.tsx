// "Manual" must reach Claude Code as `--permission-mode default`: with no flag it starts in the
// person's `defaultMode`, or its own `auto`. An agent file's own mode still beats an untouched
// picker. These read the two dialogs' real request bodies.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type * as SandboxModelOptionsModule from "@/hooks/useSandboxModelOptions";
import type * as UseConversationsModule from "@/hooks/useConversations";
import type * as HostWorktreesModule from "@/hooks/useHostWorktrees";
import type * as AgentLabelsModule from "@/lib/agentLabels";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";

import { TooltipProvider } from "@/components/ui/tooltip";
import { useSessionAgent } from "@/hooks/useAgents";
import { useAvailableAgents } from "@/hooks/useAvailableAgents";
import { useSession } from "@/hooks/useSession";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { CLAUDE_NATIVE_PERMISSION_MODES } from "@/lib/claudePermissionMode";
import { useClaudeArgs } from "@/lib/forkClaudeLaunchArgs";
import { authenticatedFetch } from "@/lib/identity";
import { nativeWrapperLabelsForAgent } from "@/lib/nativeCodingAgents";
import { testAgent } from "@/test/agentFixtures";
import { ForkSessionDialog } from "./ForkSessionDialog";
import { NewChatLandingScreen, resetLandingDraft } from "./NewChatDialog";

vi.mock("@/lib/identity", () => ({
  authenticatedFetch: vi.fn(),
  getCurrentUserId: vi.fn(() => null),
  resolveIdentity: vi.fn(async () => null),
}));
vi.mock("@/lib/agentBundle", () => ({ buildAgentBundle: async () => new File([], "a.tar.gz") }));
vi.mock("@/store/chatStore", () => ({ setPendingInitialPrompt: vi.fn() }));
vi.mock("@/hooks/useSandboxModelOptions", async (importOriginal) => ({
  ...(await importOriginal<typeof SandboxModelOptionsModule>()),
  useSandboxModelOptions: () => ({ data: undefined, isLoading: false, error: null }),
}));
vi.mock("@/hooks/useSidebarData", async () => ({
  useLoadedConversations: () => ({ data: undefined, isLoading: false }),
  useOptionalLoadedConversations: () => undefined,
  ...(await import("@/test/loadedRowsMock")).loadedRowsSelectorMocks(() => undefined),
}));
vi.mock("@/hooks/useSkills", () => ({
  useSkills: () => ({ skills: [], skillsStatus: "ready", refetch: vi.fn() }),
}));
vi.mock("@/hooks/useHosts", () => {
  const hosts = { data: [{ host_id: "host_1", name: "box", owner: "me", status: "online" }] };
  const models = { data: [], isLoading: false, error: null };
  return {
    useHosts: () => hosts,
    useHostFileMentions: () => null,
    useHostModelOptions: () => models,
    useInstallHarness: () => ({ mutate: vi.fn(), isPending: false }),
    useInstallingHarnesses: () => new Set<string>(),
  };
});
vi.mock("@/hooks/useAvailableAgents", () => ({
  useAvailableAgents: vi.fn(),
  prefetchAvailableAgentDetails: vi.fn(),
}));
vi.mock("@/hooks/useAgents", () => ({ useSessionAgent: vi.fn() }));
vi.mock("@/hooks/useSession", () => ({
  sessionQueryOptions: vi.fn(),
  useSession: vi.fn(),
}));
vi.mock("@/hooks/useHostFilesystem", () => ({
  useHostFilesystem: () => ({ data: undefined }),
  useCreateHostDirectory: () => ({ mutateAsync: vi.fn(), isPending: false }),
  checkHostDirectory: async () => null,
  hostDirectoryMissing: () => false,
}));
vi.mock("@/hooks/useHostWorktrees", async (importOriginal) => ({
  ...(await importOriginal<typeof HostWorktreesModule>()),
  useHostWorktrees: () => ({ data: [], isError: false }),
  hostWorktreesQueryOptions: (hostId: string, repoPath: string) => ({
    queryKey: ["host-worktrees", hostId, repoPath],
    queryFn: async () => [],
  }),
}));
vi.mock("@/hooks/useDirectorySessions", () => ({ useDirectorySessions: () => ({ data: [] }) }));
vi.mock("@/hooks/RunnerHealthProvider", () => ({
  useRunnerHealthRegistration: () => new Map<string, boolean>(),
}));
vi.mock("@/hooks/useConversations", async (importOriginal) => ({
  ...(await importOriginal<typeof UseConversationsModule>()),
  useProjects: () => ({ data: [], isLoading: false }),
  useProjectConfig: () => ({ data: undefined, isLoading: false }),
}));
vi.mock("@/lib/agentLabels", async (importOriginal) => ({
  ...(await importOriginal<typeof AgentLabelsModule>()),
  useWorkspaceTrustPreAnsweredHarnesses: () => new Set<string>(),
  useBrainHarnessLabels: () => ({
    "acp:copilot-cli": "Copilot ACP",
    "claude-sdk": "Claude SDK",
    codex: "Codex",
    copilot: "GitHub Copilot",
    "devin-native": "Devin",
  }),
  useHarnessEffortFamilies: () => ({ "acp:copilot-cli": "copilot-acp" }),
  useHarnessSetupSteps: () => ({}),
}));

const CLAUDE = testAgent("ag_claude", "claude-native-ui", {
  display_name: "Claude Code",
  harness: "claude-native",
});
const CODEX = testAgent("ag_codex", "codex-native-ui", {
  display_name: "Codex",
  harness: "codex-native",
});
// Any other Claude agent: its file may name a `permission_mode`, which the web can't see.
const custom = (id: string) => testAgent(id, "reviewer", { harness: "claude-native" });
const flag = (mode: string) => ["--permission-mode", mode];

function offer(...agents: (typeof CLAUDE)[]) {
  vi.mocked(useAvailableAgents).mockReturnValue({
    data: agents,
  } as ReturnType<typeof useAvailableAgents>);
}

function renderWithProviders(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <CapabilitiesProvider info={{ ...FALLBACK_SERVER_INFO }}>
        <TooltipProvider>
          <MemoryRouter>{ui}</MemoryRouter>
        </TooltipProvider>
      </CapabilitiesProvider>
    </QueryClientProvider>,
  );
}

/** The body of the POST to `url`, once the dialog has sent it. */
async function postedBody(url: string): Promise<Record<string, unknown>> {
  const sent = () =>
    vi.mocked(authenticatedFetch).mock.calls.find(([to, init]) => to === url && init?.body);
  await waitFor(() => expect(sent()).toBeDefined());
  return JSON.parse(sent()![1]!.body as string);
}

beforeEach(() => {
  vi.mocked(authenticatedFetch)
    .mockReset()
    .mockResolvedValue({ ok: true, json: async () => ({ id: "conv_new" }) } as Response);
  offer(CLAUDE, CODEX);
  resetLandingDraft();
  localStorage.clear();
  localStorage.setItem("omnigent:recent-workspaces", JSON.stringify({ host_1: ["/work/repo"] }));
});
afterEach(cleanup);

/** Creates a session in New Chat after picking `picks` in turn; answers the sent body. */
async function createdBody(picks: string[] = []): Promise<Record<string, unknown>> {
  renderWithProviders(<NewChatLandingScreen />);
  const chip = await screen.findByTestId("new-chat-landing-permission-chip");
  await waitFor(() => expect(chip).toBeEnabled());
  for (const mode of picks) {
    fireEvent.pointerDown(chip, { button: 0 });
    fireEvent.click(screen.getByTestId(`new-chat-landing-permission-option-${mode}`));
  }
  fireEvent.change(screen.getByTestId("new-chat-landing-input"), { target: { value: "ship it" } });
  await waitFor(() => expect(screen.getByTestId("new-chat-landing-submit")).toBeEnabled());
  fireEvent.click(screen.getByTestId("new-chat-landing-submit"));
  return postedBody("/v1/sessions");
}

describe("New Chat with Claude Code", () => {
  it.each<[string, string | null, string]>([
    ["untouched", null, "default"],
    ...CLAUDE_NATIVE_PERMISSION_MODES.map(({ value, label }): [string, string, string] => [
      label,
      value,
      value,
    ]),
  ])("sends the mode for %s", async (_name, pick, sent) => {
    const body = await createdBody(pick === null ? [] : [pick]);
    expect(body.terminal_launch_args).toEqual(flag(sent));
  });
});

describe("New Chat with an agent whose file the web can't see", () => {
  // The server adds the flag to this pair, unless the agent file names a mode.
  it("leaves an untouched picker to the server", async () => {
    offer(custom("ag_untouched"));
    const body = await createdBody();
    expect(body).toHaveProperty("terminal_launch_args", null);
    expect(body.automatic_approval).toBe(false);
  });

  it.each([
    ["Manual", "ag_manual", ["plan", "default"], "default"],
    ["Plan", "ag_plan", ["plan"], "plan"],
  ])("sends a picked %s over the file's mode", async (_name, id, picks, sent) => {
    offer(custom(id));
    const body = await createdBody(picks);
    expect(body.terminal_launch_args).toEqual(flag(sent));
    expect(body).not.toHaveProperty("automatic_approval");
  });
});

describe("what New Chat's picker shows", () => {
  const chip = () => screen.findByTestId("new-chat-landing-permission-chip");

  it("says the agent decides, until a mode is picked", async () => {
    offer(custom("ag_shown"));
    renderWithProviders(<NewChatLandingScreen />);
    const picker = await chip();
    await waitFor(() => expect(picker).toBeEnabled());
    expect(picker).toHaveAccessibleName("Permission mode: Agent's mode");

    fireEvent.pointerDown(picker, { button: 0 });
    fireEvent.click(screen.getByTestId("new-chat-landing-permission-option-default"));

    expect(picker).toHaveAccessibleName("Permission mode: Manual");
  });

  /** Opens New Chat on a custom agent and picks Manual over "Agent's mode". */
  async function pickManual(): Promise<HTMLElement> {
    offer(custom("ag_picked"));
    renderWithProviders(<NewChatLandingScreen />);
    const picker = await chip();
    await waitFor(() => expect(picker).toBeEnabled());
    fireEvent.pointerDown(picker, { button: 0 });
    fireEvent.click(screen.getByTestId("new-chat-landing-permission-option-default"));
    return picker;
  }

  it("brings a pick back with the draft it was made in", async () => {
    await pickManual();
    cleanup();
    renderWithProviders(<NewChatLandingScreen />);

    const picker = await chip();
    await waitFor(() => expect(picker).toHaveAccessibleName("Permission mode: Manual"));
  });

  it("forgets a pick once its chat has started", async () => {
    await pickManual();
    fireEvent.change(screen.getByTestId("new-chat-landing-input"), { target: { value: "go" } });
    await waitFor(() => expect(screen.getByTestId("new-chat-landing-submit")).toBeEnabled());
    fireEvent.click(screen.getByTestId("new-chat-landing-submit"));
    await postedBody("/v1/sessions");
    cleanup();
    vi.mocked(authenticatedFetch).mockClear();

    const body = await createdBody();

    expect(body).toHaveProperty("terminal_launch_args", null);
    expect(body.automatic_approval).toBe(false);
  });

  it("shows Manual for the built-in agent", async () => {
    renderWithProviders(<NewChatLandingScreen />);
    const picker = await chip();
    await waitFor(() => expect(picker).toBeEnabled());
    expect(picker).toHaveAccessibleName("Permission mode: Manual");
  });
});

// New Chat uploads an unsaved agent with its session: its own request, built apart from the one
// that names a saved agent.
describe("an unsaved custom agent", () => {
  const efforts = [{ reasoningEffort: "low" }, { reasoningEffort: "high" }];
  const models = ["a", "b"].map((id) => ({
    id: `model-${id}`,
    displayName: `Model ${id}`,
    isDefault: id === "a",
    supportedReasoningEfforts: efforts,
  }));

  beforeEach(() => {
    vi.mocked(authenticatedFetch).mockImplementation(async (url) => {
      const body = String(url).includes("/acp-model-options/")
        ? { models }
        : { session_id: "conv_new" };
      return { ok: true, json: async () => body } as Response;
    });
  });

  /** Creates a custom agent on the harness labelled `harness` in the open New Chat. */
  async function draftAgent(harness: string): Promise<void> {
    fireEvent.pointerDown(await screen.findByTestId("new-chat-landing-agent-select"), {
      button: 0,
    });
    fireEvent.click(screen.getByTestId("new-chat-landing-custom-agents"));
    fireEvent.click(screen.getByTestId("new-chat-landing-create-agent"));
    const name = await screen.findByTestId("create-agent-name");
    fireEvent.change(name, { target: { value: "my-agent" } });
    fireEvent.pointerDown(screen.getByTestId("create-agent-harness"), { button: 0 });
    fireEvent.click(screen.getByTestId("create-agent-harness"));
    fireEvent.click(screen.getByRole("option", { name: harness }));
    fireEvent.change(screen.getByTestId("create-agent-model"), { target: { value: "own-model" } });
    fireEvent.click(screen.getByTestId("create-agent-submit"));
    await waitFor(() => expect(screen.queryByTestId("create-agent-dialog")).toBeNull());
  }

  /** Sends the first message and answers the metadata uploaded with the agent. */
  async function uploadedMetadata(): Promise<Record<string, unknown>> {
    fireEvent.change(screen.getByTestId("new-chat-landing-input"), { target: { value: "go" } });
    await waitFor(() => expect(screen.getByTestId("new-chat-landing-submit")).toBeEnabled());
    fireEvent.click(screen.getByTestId("new-chat-landing-submit"));
    const upload = () =>
      vi.mocked(authenticatedFetch).mock.calls.find(([, init]) => init?.body instanceof FormData);
    await waitFor(() => expect(upload()).toBeDefined());
    return JSON.parse((upload()![1]!.body as FormData).get("metadata") as string);
  }

  it("sends its picked mode, and no model or effort picked for the agent before", async () => {
    const builtIn = { display_name: "Copilot ACP", harness: "acp:copilot-cli" };
    offer(testAgent("ag_acp", "Copilot ACP", builtIn));
    renderWithProviders(<NewChatLandingScreen />);
    const input = await screen.findByTestId("new-chat-landing-input");
    const cycle = (code: "KeyM" | "KeyE") =>
      fireEvent.keyDown(input, { code, ctrlKey: true, altKey: true });
    // The first press that finds the loaded models picks the one after the default.
    await waitFor(() => expect(cycle("KeyM")).toBe(false));
    cycle("KeyE");
    // Both picks show in a preview, which covers the agent picker until it is closed.
    fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });

    await draftAgent("Devin");
    fireEvent.pointerDown(screen.getByTestId("new-chat-landing-permission-chip"), { button: 0 });
    fireEvent.click(screen.getByTestId("new-chat-landing-permission-option-smart"));
    const metadata = await uploadedMetadata();

    expect(metadata).toHaveProperty("terminal_launch_args", flag("smart"));
    expect(metadata).not.toHaveProperty("model_override");
    expect(metadata).not.toHaveProperty("reasoning_effort");
  });

  // The permission modes of the SDK harnesses and of Copilot are not offered for an unsaved agent.
  it.each([
    ["Claude SDK", false],
    ["Codex", false],
    ["GitHub Copilot", false],
    ["Copilot ACP", false],
    ["Devin", true],
  ])("sends nothing that wasn't picked for %s", async (harness, hasModes) => {
    renderWithProviders(<NewChatLandingScreen />);
    await screen.findByTestId("new-chat-landing-agent-select");
    await draftAgent(harness);
    expect(screen.queryByTestId("new-chat-landing-permission-chip") !== null).toBe(hasModes);

    const metadata = await uploadedMetadata();

    for (const field of ["terminal_launch_args", "model_override", "reasoning_effort"]) {
      expect(metadata).not.toHaveProperty(field);
    }
    expect(metadata).toHaveProperty("workspace", "/work/repo");
  });
});

describe("New Chat's agent chip", () => {
  // The built-in ACP agent is called after its harness; a person's own agent is not.
  it.each([
    ["ag_acp", "Copilot ACP", "Copilot ACP"],
    ["ag_own", "Docs writer", "Docs writer, SDK Copilot ACP"],
  ])("names %s's agent and harness once each", async (id, name, spoken) => {
    offer(testAgent(id, id, { display_name: name, harness: "acp:copilot-cli" }));
    renderWithProviders(<NewChatLandingScreen />);

    const chip = await screen.findByTestId("new-chat-landing-agent-select");

    await waitFor(() => expect(chip).toHaveAccessibleName(spoken));
    expect(chip.textContent?.split("Copilot ACP")).toHaveLength(2);
  });
});

const RESTRICTED = ["--disallowedTools", "Bash(rm:*)", "--add-dir", "/x"];

describe("a session-start screen", () => {
  // It creates a session, so the server applies the agent file's mode only if none is sent.
  it.each([
    ["the built-in agent", CLAUDE, flag("default")],
    ["a custom agent", custom("ag_review"), undefined],
  ])("sends an untouched Manual only for a file it knows: %s", (_name, agent, sent) => {
    const { result } = renderHook(() =>
      useClaudeArgs("default", { permission: false }, {}, null, agent, false),
    );
    expect(result.current).toEqual({ args: sent, shown: sent ? "default" : "Not known" });
  });
});

interface ForkedSource {
  agent?: typeof CLAUDE;
  target?: typeof CLAUDE;
  labels?: Record<string, string>;
  args?: string[];
  /** Snapshot fields that differ from the bound agent's. */
  snapshot?: { agentName?: string; subAgentName?: string };
  /** The dialog is "Continue in another directory", whose folder starts empty. */
  recovery?: boolean;
}

/** Opens the fork dialog on a session of `source` with `target` picked, then picks `picks`. */
function renderFork(source: ForkedSource, picks: string[] = []): HTMLElement {
  const agent = source.agent ?? CLAUDE;
  const target = source.target;
  if (target) offer(agent, target);
  vi.mocked(useSessionAgent).mockReturnValue({ data: agent } as unknown as ReturnType<
    typeof useSessionAgent
  >);
  const session = {
    id: "conv_src",
    agentName: agent.name,
    harness: agent.harness,
    labels: { ...nativeWrapperLabelsForAgent(agent), ...source.labels },
    terminalLaunchArgs: source.args ?? null,
    ...source.snapshot,
  };
  vi.mocked(useSession).mockReturnValue({
    session,
    isLoading: false,
    error: null,
  } as unknown as ReturnType<typeof useSession>);
  renderWithProviders(
    <ForkSessionDialog
      sourceSessionId="conv_src"
      workspaceRecovery={source.recovery}
      open
      onOpenChange={vi.fn()}
    />,
  );
  if (source.recovery) {
    const directory = screen.getByRole("combobox", { name: "Working directory path" });
    fireEvent.change(directory, { target: { value: "/work/repo" } });
  }
  if (target) {
    fireEvent.click(screen.getByTestId("fork-session-agent-select"));
    fireEvent.click(screen.getByTestId(`fork-session-agent-option-${target.id}`));
  }
  for (const name of picks) {
    fireEvent.click(screen.getByTestId("fork-session-config-permission"));
    fireEvent.click(screen.getByRole("option", { name }));
  }
  return screen.getByTestId("fork-session-config-permission");
}

/** Forks as `renderFork` sets it up; answers the sent launch args. */
async function forkedArgs(source: ForkedSource, picks: string[] = []): Promise<unknown> {
  renderFork(source, picks);
  fireEvent.click(screen.getByTestId("fork-session-submit"));
  return (await postedBody("/v1/sessions/conv_src/fork")).terminal_launch_args;
}

describe("forking into Claude Code", () => {
  it.each(CLAUDE_NATIVE_PERMISSION_MODES)("sends a picked $label", async ({ value, label }) => {
    // Re-picking the shown value is no change, so reach Manual by way of Plan.
    const picks = value === "default" ? ["Plan", label] : [label];
    expect(await forkedArgs({}, picks)).toEqual(flag(value));
  });

  // A same-agent fork's own args travel with the mode, so creation checks all of them.
  const own = custom("ag_review");
  const manual = flag("default");
  // A sub-agent's snapshot names the sub-agent, not the agent the fork binds.
  const child = { snapshot: { agentName: "reviewer", subAgentName: "reviewer" } };
  const clone = { snapshot: { agentName: `${CLAUDE.name} (fork ag_a)` } };
  it.each([
    ["a session without a mode", {}, manual],
    ["another agent's session", { agent: CODEX, target: CLAUDE, args: RESTRICTED }, manual],
    ["another agent's, into a custom one", { agent: CODEX, target: own }, manual],
    ["a custom agent's session", { agent: own }, manual],
    // The server copies a same-agent source's own args.
    ["a session launched in Plan", { args: flag("plan") }, undefined],
    ["a custom agent's session in Plan", { agent: own, args: flag("plan") }, undefined],
    ["a restricted session", { args: RESTRICTED }, [...RESTRICTED, ...manual]],
    ["a clone's name", { ...clone, args: RESTRICTED }, [...RESTRICTED, ...manual]],
    ["a sub-agent's session", { ...child, args: RESTRICTED }, [...RESTRICTED, ...manual]],
    ["a restricted session in Plan", { args: [...RESTRICTED, ...flag("plan")] }, undefined],
    // The picker reads neither one-word spelling, so the stricter modes stay.
    ["a one-word Plan", { args: [...RESTRICTED, "--permission-mode=plan"] }, undefined],
    ["a one-word Don't ask", { args: ["--permission-mode=dontAsk"] }, undefined],
    ["a one-word Accept edits", { args: ["--permission-mode=acceptEdits"] }, manual],
    ["a skip-permissions flag", { args: ["--dangerously-skip-permissions"] }, manual],
    [
      "args ending in text",
      { args: ["--add-dir", "/x", "--", "hi"] },
      ["--add-dir", "/x", ...manual, "--", "hi"],
    ],
    // A request never repeats the option that names a conversation.
    ["a session with a session ID", { args: ["--session-id", "abc", ...RESTRICTED] }, undefined],
    ["a resumed session", { args: ["--resume=abc"] }, undefined],
    ["a continued session", { args: ["-c"] }, undefined],
  ])("sends what an untouched picker shows for %s", async (_name, source, sent) => {
    expect(await forkedArgs(source)).toEqual(sent);
  });

  it.each([
    ["a restricted session", { args: RESTRICTED }, ["Plan"], [...RESTRICTED, ...flag("plan")]],
    [
      "a restricted session in Plan",
      { args: [...flag("plan"), ...RESTRICTED] },
      ["Manual"],
      [...RESTRICTED, ...manual],
    ],
    ["a resumed session", { args: ["--resume", "abc"] }, ["Plan"], flag("plan")],
    [
      "a sub-agent's session",
      { ...child, args: RESTRICTED },
      ["Plan"],
      [...RESTRICTED, ...flag("plan")],
    ],
    ["another agent's session", { agent: CODEX, target: CLAUDE }, ["Plan"], flag("plan")],
  ])("sends a pick for %s", async (_name, source, picks, sent) => {
    expect(await forkedArgs(source, picks)).toEqual(sent);
  });

  const live = { "omnigent.claude_native.permission_mode": "plan" };
  it.each<[string, ForkedSource, string]>([
    ["a restricted session", { args: RESTRICTED }, "Manual"],
    ["a sub-agent's session", { ...child, args: RESTRICTED }, "Manual"],
    ["a session launched in Accept edits", { args: flag("acceptEdits") }, "Accept edits"],
    ["a one-word Plan", { args: ["--permission-mode=plan"] }, "Plan"],
    // Nothing can be sent for these, so the server copies the source.
    ["a resumed session", { args: ["--resume=abc"] }, "Not known"],
    ["a session with a session ID", { args: ["--session-id", "abc"] }, "Not known"],
    ["a resumed session in Plan", { args: ["-c", ...flag("plan")] }, "Plan"],
    ["a skip-permissions resume", { args: ["-c", "--dangerously-skip-permissions"] }, "Bypass"],
    // The label says where the source is now; the fork starts from its args.
    ["a session switched to Plan since", { labels: live }, "Not known"],
  ])("shows what an untouched fork of %s starts in", (_name, source, shown) => {
    expect(renderFork(source)).toHaveTextContent(shown);
  });

  it("starts in Manual when Manual is picked over Not known", async () => {
    const picker = renderFork({ args: ["--resume=abc"] }, ["Manual"]);
    expect(picker).toHaveTextContent("Manual");
    fireEvent.click(screen.getByTestId("fork-session-submit"));
    const body = await postedBody("/v1/sessions/conv_src/fork");
    expect(body.terminal_launch_args).toEqual(manual);
  });

  // Without the source's args a sent mode would replace them.
  it("offers no way to fork before the source has loaded", () => {
    vi.mocked(useSessionAgent).mockReturnValue({ data: CLAUDE } as unknown as ReturnType<
      typeof useSessionAgent
    >);
    vi.mocked(useSession).mockReturnValue({
      session: null,
      isLoading: true,
      error: null,
    } as unknown as ReturnType<typeof useSession>);
    renderWithProviders(
      <ForkSessionDialog sourceSessionId="conv_src" open onOpenChange={vi.fn()} />,
    );
    expect(screen.getByTestId("fork-session-unavailable")).toBeInTheDocument();
    expect(screen.queryByTestId("fork-session-submit")).toBeNull();
  });

  it.each([
    ["nothing for an untouched picker", false, undefined],
    ["a pick alone, as upstream does", true, flag("default")],
  ])("has %s while the source is not loaded", (_name, picked, sent) => {
    const { result } = renderHook(() =>
      useClaudeArgs("default", { permission: picked }, undefined, null, CLAUDE, true),
    );
    expect(result.current.args).toEqual(sent);
  });

  // Continuing a chat whose folder is gone changes nothing that nobody picked.
  const recorded = { "omnigent.claude_native.permission_mode": "default" };
  const gone = { recovery: true };
  it.each<[string, ForkedSource, string[], unknown, string]>([
    ["a source that names no mode", gone, [], undefined, "Not known"],
    ["a restricted one", { ...gone, args: RESTRICTED }, [], undefined, "Not known"],
    ["one in Accept edits", { ...gone, args: flag("acceptEdits") }, [], undefined, "Accept edits"],
    [
      "one recorded in Manual",
      { ...gone, args: RESTRICTED, labels: recorded },
      [],
      [...RESTRICTED, ...manual],
      "Manual",
    ],
    ["a pick", { ...gone, args: RESTRICTED }, ["Plan"], [...RESTRICTED, ...flag("plan")], "Plan"],
  ])("continues %s as it was", async (_name, source, picks, sent, shown) => {
    const picker = renderFork(source, picks);
    expect(picker).toHaveTextContent(shown);
    fireEvent.click(screen.getByTestId("fork-session-submit"));
    const body = await postedBody("/v1/sessions/conv_src/fork");
    expect(body.terminal_launch_args).toEqual(sent);
  });

  // The server refuses any flag here and asks for approval itself.
  it.each(["omnigent.project_identity_id", "omnigent.role_approval_required"])(
    "sends no flag for a Factory role's Manual (%s)",
    async (role) => {
      const labels = { [role]: "1" };
      expect(await forkedArgs({ labels })).toBeUndefined();
      cleanup();
      vi.mocked(authenticatedFetch).mockClear();
      expect(await forkedArgs({ labels }, ["Plan", "Manual"])).toEqual([]);
    },
  );
});
