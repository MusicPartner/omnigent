// "Manual" must reach Claude Code as `--permission-mode default`: with no flag it starts in the
// person's `defaultMode`, or its own `auto`. These read the two dialogs' real request bodies.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type * as SandboxModelOptionsModule from "@/hooks/useSandboxModelOptions";
import type * as UseConversationsModule from "@/hooks/useConversations";
import type * as HostWorktreesModule from "@/hooks/useHostWorktrees";
import type * as AgentLabelsModule from "@/lib/agentLabels";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";

import { TooltipProvider } from "@/components/ui/tooltip";
import { useSessionAgent } from "@/hooks/useAgents";
import { useAvailableAgents } from "@/hooks/useAvailableAgents";
import { useSession } from "@/hooks/useSession";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { CLAUDE_NATIVE_PERMISSION_MODES } from "@/lib/claudePermissionMode";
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
const flag = (mode: string) => ["--permission-mode", mode];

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
  vi.mocked(useAvailableAgents).mockReturnValue({
    data: [CLAUDE, CODEX],
  } as ReturnType<typeof useAvailableAgents>);
  resetLandingDraft();
  localStorage.clear();
  localStorage.setItem("omnigent:recent-workspaces", JSON.stringify({ host_1: ["/work/repo"] }));
});
afterEach(cleanup);

describe("New Chat with Claude Code", () => {
  it.each<[string, string | null, string]>([
    ["untouched", null, "default"],
    ...CLAUDE_NATIVE_PERMISSION_MODES.map(({ value, label }): [string, string, string] => [
      label,
      value,
      value,
    ]),
  ])("sends the mode for %s", async (_name, pick, sent) => {
    renderWithProviders(<NewChatLandingScreen />);
    const chip = await screen.findByTestId("new-chat-landing-permission-chip");
    await waitFor(() => expect(chip).toBeEnabled());
    if (pick !== null) {
      fireEvent.pointerDown(chip, { button: 0 });
      fireEvent.click(screen.getByTestId(`new-chat-landing-permission-option-${pick}`));
    }
    fireEvent.change(screen.getByTestId("new-chat-landing-input"), {
      target: { value: "ship it" },
    });
    await waitFor(() => expect(screen.getByTestId("new-chat-landing-submit")).toBeEnabled());
    fireEvent.click(screen.getByTestId("new-chat-landing-submit"));

    expect((await postedBody("/v1/sessions")).terminal_launch_args).toEqual(flag(sent));
  });
});

/** Forks a session of `source`, picking `picks` in turn; answers the sent launch args. */
async function forkedArgs(
  source: { agent?: typeof CLAUDE; labels?: Record<string, string>; args?: string[] },
  picks: string[] = [],
): Promise<unknown> {
  const agent = source.agent ?? CLAUDE;
  vi.mocked(useSessionAgent).mockReturnValue({ data: agent } as unknown as ReturnType<
    typeof useSessionAgent
  >);
  const session = {
    id: "conv_src",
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
  if (agent !== CLAUDE) {
    fireEvent.click(screen.getByTestId("fork-session-agent-select"));
    fireEvent.click(screen.getByTestId(`fork-session-agent-option-${CLAUDE.id}`));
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

  it.each([
    ["a session without a mode", {}, flag("default")],
    ["another agent's session", { agent: CODEX }, flag("default")],
    // The server copies a same-agent source's own args.
    ["a session launched in Plan", { args: flag("plan") }, undefined],
  ])("sends what an untouched picker shows for %s", async (_name, source, sent) => {
    expect(await forkedArgs(source)).toEqual(sent);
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
