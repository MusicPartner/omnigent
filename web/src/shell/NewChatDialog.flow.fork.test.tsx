// Fork cases for the New chat create flow, kept out of the upstream `NewChatDialog.test.tsx` and
// `NewChatDialog.flow.test.tsx`.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { TooltipProvider } from "@/components/ui/tooltip";
import { useAvailableAgents, type AvailableAgent } from "@/hooks/useAvailableAgents";
import type * as ConversationsModule from "@/hooks/useConversations";
import { useHostModelOptions } from "@/hooks/useHosts";
import type * as HostWorktreesModule from "@/hooks/useHostWorktrees";
import type * as SandboxModelOptionsModule from "@/hooks/useSandboxModelOptions";
import type * as AgentLabelsModule from "@/lib/agentLabels";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { authenticatedFetch } from "@/lib/identity";
import { testAgent } from "@/test/agentFixtures";
import { NewChatLandingScreen, resetLandingDraft } from "./NewChatDialog";

vi.mock("@/hooks/useSandboxModelOptions", async (importOriginal) => ({
  ...(await importOriginal<typeof SandboxModelOptionsModule>()),
  useSandboxModelOptions: () => ({ data: undefined, isLoading: false, error: null }),
}));
vi.mock("@/hooks/useSidebarData", async () => ({
  useLoadedConversations: () => ({ data: undefined }),
  useOptionalLoadedConversations: () => undefined,
  ...(await import("@/test/loadedRowsMock")).loadedRowsSelectorMocks(() => undefined),
}));
vi.mock("@/hooks/useSkills", () => ({
  useSkills: () => ({ skills: [], skillsStatus: "ready", refetch: vi.fn() }),
}));
vi.mock("@/lib/routing", () => ({
  useLocation: () => ({ hash: "", state: null }),
  useReplaceSearchParams: () => vi.fn(),
  useNavigate: () => vi.fn(),
  useSearchParams: () => [new URLSearchParams(), vi.fn()],
}));
vi.mock("@/store/chatStore", () => ({
  beginLocalConversation: () => null,
  hasPendingLocalMessage: () => true,
  hydrateLocalConversation: vi.fn(),
  removeLocalConversation: () => false,
  setPendingInitialPrompt: vi.fn(),
}));
vi.mock("@/lib/sessionUpdatesSocket", () => ({
  nextPushedSession: () => new Promise(() => {}),
  sessionUpdatesSocket: { subscribeStatus: () => () => {}, isConnected: () => true },
}));
vi.mock("@/lib/identity", () => ({
  authenticatedFetch: vi.fn(),
  getCurrentUserId: () => null,
  resolveIdentity: async () => null,
}));
vi.mock("@/hooks/useHosts", () => {
  const hosts = { data: [{ host_id: "host_1", name: "laptop", owner: "me", status: "online" }] };
  return {
    useHostFileMentions: () => null,
    useHosts: () => hosts,
    useHostModelOptions: vi.fn(),
    useInstallHarness: () => ({ mutate: vi.fn(), isPending: false }),
    useInstallingHarnesses: () => new Set<string>(),
  };
});
vi.mock("@/hooks/useAvailableAgents", () => ({
  useAvailableAgents: vi.fn(),
  prefetchAvailableAgentDetails: vi.fn(),
}));
vi.mock("@/hooks/useHostFilesystem", () => ({
  useHostFilesystem: () => ({ data: undefined }),
  useCreateHostDirectory: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));
vi.mock("@/hooks/useHostWorktrees", async (importOriginal) => ({
  ...(await importOriginal<typeof HostWorktreesModule>()),
  useHostWorktrees: () => ({ data: [], isPlaceholderData: false }),
}));
vi.mock("@/hooks/useDirectorySessions", () => ({ useDirectorySessions: () => ({ data: [] }) }));
vi.mock("@/hooks/RunnerHealthProvider", () => ({ useRunnerHealthRegistration: () => new Map() }));
vi.mock("@/hooks/useConversations", async (importOriginal) => ({
  ...(await importOriginal<typeof ConversationsModule>()),
  useProjects: () => ({ data: [] }),
  useProjectConfig: () => ({ data: null, isLoading: false }),
  useConversations: () => ({ data: undefined }),
}));
vi.mock("@/lib/agentLabels", async (importOriginal) => ({
  ...(await importOriginal<typeof AgentLabelsModule>()),
  useWorkspaceTrustPreAnsweredHarnesses: () => new Set<string>(),
  useBrainHarnessLabels: () => ({}),
  useHarnessSetupSteps: () => ({}),
}));

function setAgents(agents: AvailableAgent[]): void {
  vi.mocked(useAvailableAgents).mockReturnValue({ data: agents } as ReturnType<
    typeof useAvailableAgents
  >);
}

function setModels(data: object[]): void {
  vi.mocked(useHostModelOptions).mockReturnValue({
    data,
    isLoading: false,
  } as unknown as ReturnType<typeof useHostModelOptions>);
}

/** Render with `workspace` as the host's recent, and wait for the chip to show `folder`. */
async function renderLanding(workspace: string, folder: string): Promise<void> {
  localStorage.setItem("omnigent:recent-workspaces", JSON.stringify({ host_1: [workspace] }));
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <CapabilitiesProvider info={FALLBACK_SERVER_INFO}>
        <TooltipProvider>
          <NewChatLandingScreen />
        </TooltipProvider>
      </CapabilitiesProvider>
    </QueryClientProvider>,
  );
  await waitFor(() =>
    expect(screen.getByTestId("new-chat-landing-workspace-chip")).toHaveTextContent(folder),
  );
}

function typeMessage(text: string): void {
  fireEvent.change(screen.getByTestId("new-chat-landing-input"), { target: { value: text } });
}

beforeEach(() => {
  vi.mocked(authenticatedFetch).mockReset();
  resetLandingDraft();
  localStorage.clear();
  sessionStorage.clear();
});

afterEach(() => {
  cleanup();
  localStorage.clear();
});

describe("NewChatLandingScreen create flow", () => {
  it("pins the displayed catalog default for claude-native", async () => {
    setAgents([testAgent("ag_native", "claude-native-ui", { harness: "claude-native" })]);
    setModels([
      { id: "haiku", model: "claude-haiku-4-5", displayName: "Haiku 4.5", isDefault: true },
    ]);
    vi.mocked(authenticatedFetch).mockResolvedValueOnce({
      ok: true,
      json: async () => ({ id: "conv_native" }),
    } as unknown as Response);

    await renderLanding("/Users/corey/universe/src/foo", "foo");
    // The named catalog default is what the picker shows, so pin it at create
    // time instead of allowing Claude's local config to silently disagree.
    typeMessage("go");
    fireEvent.click(screen.getByTestId("new-chat-landing-submit"));

    await waitFor(() => expect(authenticatedFetch).toHaveBeenCalledTimes(1));
    const [, init] = vi.mocked(authenticatedFetch).mock.calls[0] as [string, RequestInit];
    const body = JSON.parse(init.body as string);
    expect(body.model_override).toBe("claude-haiku-4-5");
    expect(body.reasoning_effort).toBeUndefined();
  });
});

describe("NewChatLandingScreen for GitHub Copilot", () => {
  const MODES = {
    permission_modes: ["manual", "assisted", "allow-all"],
    execution_modes: ["agent", "plan", "autopilot"],
  };
  const permission = () => screen.findByRole("button", { name: /^Permission mode/ });
  const execution = () => screen.findByRole("button", { name: /^Execution mode/ });
  const pick = async (button: HTMLElement, item: string) => {
    fireEvent.pointerDown(button, { button: 0 });
    fireEvent.click(await screen.findByRole("menuitemradio", { name: item }));
  };

  it.each([
    ["copilot-native-ui", "copilot-native"],
    ["Copilot SDK", "copilot"],
    ["copilot-cli", "acp:copilot-cli"],
  ])("keeps the last modes of %s and offers Plan in the + menu", async (name, harness) => {
    vi.mocked(authenticatedFetch).mockImplementation(async () =>
      Response.json({ data: [{ id: harness, capabilities: MODES }] }),
    );
    setAgents([testAgent("ag_copilot", name, { harness })]);
    setModels([]);
    await renderLanding("/work/foo", "foo");

    await pick(await permission(), "Assisted");
    fireEvent.pointerDown(screen.getByRole("button", { name: "Add" }), { button: 0 });
    fireEvent.click(await screen.findByRole("menuitem", { name: /Plan/ }));
    expect(await execution()).toHaveAccessibleName("Execution mode: Plan");

    cleanup();
    resetLandingDraft();
    await renderLanding("/work/foo", "foo");
    expect(await permission()).toHaveAccessibleName("Permission mode: Assisted");
    expect(await execution()).toHaveAccessibleName("Execution mode: Plan");

    // A mode that runs everything is for this one session.
    await pick(await permission(), "Allow all");
    expect(await permission()).toHaveAccessibleName("Permission mode: Allow all");
    cleanup();
    resetLandingDraft();
    await renderLanding("/work/foo", "foo");
    expect(await permission()).toHaveAccessibleName("Permission mode: Assisted");
  });
});

describe("NewChatLandingScreen", () => {
  it("enables Codex submit with a Windows workspace", async () => {
    setAgents([
      testAgent("a1", "claude-native-ui", { harness: "claude-native" }),
      testAgent("a2", "codex-native-ui", { harness: "codex-native" }),
    ]);
    setModels([]);
    await renderLanding("C:\\Users\\corey\\projects\\repo", "repo");
    fireEvent.pointerDown(screen.getByTestId("new-chat-landing-agent-select"), { button: 0 });
    fireEvent.click(screen.getByTestId("new-chat-landing-agent-a2"));

    typeMessage("inspect the Windows repo");

    await waitFor(() => expect(screen.getByTestId("new-chat-landing-submit")).toBeEnabled());
  });
});
