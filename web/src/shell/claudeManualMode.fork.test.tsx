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
  useBrainHarnessLabels: () => ({}),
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
// Any other Claude agent: its file may name a `permission_mode`, which the web can't see. Each
// New Chat case takes an ID of its own, because a pick is remembered by agent.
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

const RESTRICTED = ["--disallowedTools", "Bash(rm:*)", "--add-dir", "/x"];

describe("a session-start screen", () => {
  // It creates a session, so the server applies the agent file's mode only if none is sent.
  it.each([
    ["the built-in agent", CLAUDE, flag("default")],
    ["a custom agent", custom("ag_review"), undefined],
  ])("sends an untouched Manual only for a file it knows: %s", (_name, agent, sent) => {
    const { result } = renderHook(() =>
      useClaudeArgs("default", { permission: false }, {}, null, agent),
    );
    expect(result.current).toEqual(sent);
  });
});

/** Forks a session of `source` into `target`, picking `picks`; answers the sent launch args. */
async function forkedArgs(
  source: {
    agent?: typeof CLAUDE;
    target?: typeof CLAUDE;
    labels?: Record<string, string>;
    args?: string[];
  },
  picks: string[] = [],
): Promise<unknown> {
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
  };
  vi.mocked(useSession).mockReturnValue({
    session,
    isLoading: false,
    error: null,
  } as unknown as ReturnType<typeof useSession>);
  renderWithProviders(<ForkSessionDialog sourceSessionId="conv_src" open onOpenChange={vi.fn()} />);
  if (target) {
    fireEvent.click(screen.getByTestId("fork-session-agent-select"));
    fireEvent.click(screen.getByTestId(`fork-session-agent-option-${target.id}`));
  }
  for (const name of picks) {
    fireEvent.click(screen.getByTestId("fork-session-config-permission"));
    fireEvent.click(screen.getByRole("option", { name }));
  }
  fireEvent.click(screen.getByTestId("fork-session-submit"));
  return (await postedBody("/v1/sessions/conv_src/fork")).terminal_launch_args;
}

describe("forking into Claude Code", () => {
  it.each(CLAUDE_NATIVE_PERMISSION_MODES)("sends a picked $label", async ({ value, label }) => {
    // Re-picking the shown value is no change, so reach Manual by way of Plan.
    const picks = value === "default" ? ["Plan", label] : [label];
    expect(await forkedArgs({}, picks)).toEqual(flag(value));
  });

  // The server adds the pair to a same-agent source's other args; a switch drops them all.
  const own = custom("ag_review");
  it.each([
    ["a session without a mode", {}, flag("default")],
    ["another agent's session", { agent: CODEX, target: CLAUDE }, flag("default")],
    ["another agent's, into a custom one", { agent: CODEX, target: own }, flag("default")],
    ["a custom agent's session", { agent: own }, flag("default")],
    // The server copies a same-agent source's own args.
    ["a session launched in Plan", { args: flag("plan") }, undefined],
    ["a custom agent's session in Plan", { agent: own, args: flag("plan") }, undefined],
    ["a restricted session", { args: RESTRICTED }, flag("default")],
    ["a restricted session in Plan", { args: [...RESTRICTED, ...flag("plan")] }, undefined],
    // The picker reads neither one-word spelling, so the stricter modes stay.
    ["a one-word Plan", { args: [...RESTRICTED, "--permission-mode=plan"] }, undefined],
    ["a one-word Don't ask", { args: ["--permission-mode=dontAsk"] }, undefined],
    ["a one-word Accept edits", { args: ["--permission-mode=acceptEdits"] }, flag("default")],
    ["a skip-permissions flag", { args: ["--dangerously-skip-permissions"] }, flag("default")],
  ])("sends what an untouched picker shows for %s", async (_name, source, sent) => {
    expect(await forkedArgs(source)).toEqual(sent);
  });

  it.each([
    ["without a mode", RESTRICTED, ["Plan"], "plan"],
    ["with a mode", [...RESTRICTED, ...flag("plan")], ["Manual"], "default"],
  ])("sends a pick alone for a restricted session %s", async (_name, args, picks, sent) => {
    expect(await forkedArgs({ args }, picks)).toEqual(flag(sent));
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
