// What New Chat says about a harness the chosen host reports as outdated or missing.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { TooltipProvider } from "@/components/ui/tooltip";
import type * as ConnectionsModule from "@/hooks/useConnections";
import type * as ConversationsModule from "@/hooks/useConversations";
import type { Host } from "@/hooks/useHosts";
import type * as HostWorktreesModule from "@/hooks/useHostWorktrees";
import type * as SandboxModelOptionsModule from "@/hooks/useSandboxModelOptions";
import type * as AgentLabelsModule from "@/lib/agentLabels";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { refusalOf, reportIdForHarness, type HarnessReportRow } from "@/lib/harnessReport";
import type { ManagedConnection } from "@/lib/connectionsApi";
import { writeLastHarness } from "@/lib/harnessPreferences";
import { authenticatedFetch } from "@/lib/identity";
import { testAgent } from "@/test/agentFixtures";
import { harnessReportRow } from "@/test/forkSettingFixtures";
import { setupAgent } from "./ForkHarnessNotice";
import { NewChatLandingScreen, resetLandingDraft } from "./NewChatDialog";

/** The primary harnesses that New Chat lists -> their names there. */
const HARNESSES = {
  "claude-native": "Claude Code",
  "codex-native": "Codex",
  "copilot-native": "GitHub Copilot",
  "acp:copilot-cli": "Copilot ACP",
};
// Always ready, so New Chat has something to use instead.
const SPARE = "goose-native";
const AGENTS = [
  testAgent(SPARE, "goose-native-ui", { display_name: "Goose", harness: SPARE }),
  testAgent("polly", "polly", { display_name: "Polly", harness: "claude-sdk" }),
  testAgent("pi-native", "pi-native-ui", { display_name: "Pi", harness: "pi-native" }),
  ...Object.entries(HARNESSES).map(([harness, display_name]) =>
    testAgent(harness, `${harness}-ui`, { display_name, harness }),
  ),
];
/** What the host says; the sentences themselves are pinned in test_fork_harness_state.py. */
const SENTENCE = "Program 1.0.81 is too old; 1.0.119 or newer is needed. Run `program update`.";
const SHOWN = `On laptop: ${SENTENCE.replaceAll("`", "")}`;
const READY = {
  [SPARE]: true,
  ...Object.fromEntries(Object.keys(HARNESSES).map((harness) => [harness, true])),
};

let hosts: Host[] = [];
/** The project that New Chat is opened in, with its connection for each program. */
let projectConfig: object | null = null;
let connections: Partial<ManagedConnection>[] = [];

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
  useSearchParams: () => [new URLSearchParams(projectConfig ? "project=Demo" : ""), vi.fn()],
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
vi.mock("@/hooks/useHosts", () => ({
  useHostFileMentions: () => null,
  useHosts: () => ({ data: hosts }),
  useHostModelOptions: () => ({ data: [], isLoading: false }),
  useInstallHarness: () => ({ mutate: vi.fn(), isPending: false }),
  useInstallingHarnesses: () => new Set<string>(),
}));
vi.mock("@/hooks/useAvailableAgents", () => ({
  useAvailableAgents: () => ({ data: AGENTS }),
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
  useProjects: () => ({ data: projectConfig ? [{ id: "p1", name: "Demo" }] : [] }),
  useProjectConfig: () => ({ data: projectConfig, isLoading: false }),
  useConversations: () => ({ data: undefined }),
}));
vi.mock("@/hooks/useConnections", async (importOriginal) => ({
  ...(await importOriginal<typeof ConnectionsModule>()),
  useManagedConnections: (enabled: boolean) => ({ data: enabled ? connections : undefined }),
}));
vi.mock("@/lib/agentLabels", async (importOriginal) => ({
  ...(await importOriginal<typeof AgentLabelsModule>()),
  useWorkspaceTrustPreAnsweredHarnesses: () => new Set<string>(),
  useBrainHarnessLabels: () => ({ "claude-sdk": "Claude SDK", pi: "Pi" }),
  useHarnessSetupSteps: () => ({}),
}));

function report(status: number, body: object) {
  vi.mocked(authenticatedFetch).mockImplementation(
    async () => new Response(JSON.stringify(body), { status }),
  );
}

/** A host's report whose row for *harness* has the sentence. */
function reportFor(harness: string, row: Partial<HarnessReportRow> = {}) {
  const reported = harnessReportRow({
    harness: reportIdForHarness(harness),
    cannot_start: SENTENCE,
    ...row,
  });
  report(200, { object: "harness_report", host_id: "host_1", harnesses: [reported] });
}

function setHost(configured_harnesses: Host["configured_harnesses"]) {
  hosts = [
    { host_id: "host_1", name: "laptop", owner: "me", status: "online", configured_harnesses },
  ] as Host[];
}

function newChat(repair: boolean) {
  const info = {
    ...FALLBACK_SERVER_INFO,
    harness_install_enabled: repair,
    features: { ...FALLBACK_SERVER_INFO.features, harness_install: repair },
  };
  return (
    <CapabilitiesProvider info={info}>
      <TooltipProvider>
        <NewChatLandingScreen />
      </TooltipProvider>
    </CapabilitiesProvider>
  );
}

/** Open New Chat with `remembered` as the last pick. */
function open(remembered: string, repair = true) {
  localStorage.setItem("omnigent:last-agent-id", remembered);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(newChat(repair), {
    wrapper: ({ children }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  });
}

const fallback = () => screen.getByTestId("new-chat-landing-harness-fallback");
const warning = () => screen.getByTestId("new-chat-landing-harness-warning");

beforeEach(() => {
  vi.mocked(authenticatedFetch).mockReset();
  projectConfig = null;
  connections = [];
  resetLandingDraft();
  localStorage.clear();
  sessionStorage.clear();
});

afterEach(cleanup);

/** Open the picker with its "Other..." list. */
function openPicker() {
  fireEvent.pointerDown(screen.getByTestId("new-chat-landing-agent-select"), { button: 0 });
  const more = screen.queryByTestId("new-chat-landing-harness-more");
  if (more) fireEvent.click(more);
}

describe.each(Object.entries(HARNESSES))("New Chat about %s", (harness, name) => {
  it.each([
    ["binary-missing", true],
    ["version-too-low", true],
    // The reason needs no server that installs or updates.
    ["binary-missing", false],
    ["version-too-low", false],
  ])("says the host's sentence for %s, with set-up %s", async (state, repair) => {
    reportFor(harness);
    setHost({ ...READY, [harness]: state } as Host["configured_harnesses"]);
    open(harness, repair);

    // Only another ACP agent could stand in for an ACP agent, and there is none.
    const said = harness.startsWith("acp:") ? warning : fallback;
    await waitFor(() => expect(said()).toHaveTextContent(SHOWN));
  });

  it("shows it in the picker under its own name", async () => {
    reportFor(harness);
    setHost({ ...READY, [harness]: "version-too-low" } as Host["configured_harnesses"]);
    open(SPARE);
    openPicker();

    const row = screen.getByTestId(`new-chat-landing-agent-${harness}`);
    expect(row).toHaveTextContent(name);
    const badge = within(row).getByTestId(`new-chat-landing-agent-warning-${harness}`);
    fireEvent.focus(badge);
    await waitFor(() => expect(screen.getByRole("tooltip")).toHaveTextContent(SHOWN));
  });
});

const COPILOT_ACP = "acp:copilot-cli";

it.each([
  ["another terminal that is ready", { "codex-native": "needs-auth" }, "GitHub Copilot"],
  ["none that the host doesn't report", { "codex-native": undefined }, "GitHub Copilot"],
  ["upstream's next one", {}, "Codex"],
  ["no ACP agent", { "codex-native": false, "copilot-native": false }, null],
])("uses %s instead of a harness that can't start", async (_name, states, used) => {
  reportFor("claude-native");
  const others = { [SPARE]: false, "pi-native": false, [COPILOT_ACP]: true };
  setHost({ ...READY, ...others, "claude-native": "version-too-low", ...states } as never);
  open("claude-native");

  await waitFor(() => expect(used ? fallback() : warning()).toHaveTextContent(SHOWN));
  if (used) expect(fallback()).toHaveTextContent(`Using ${used} instead`);
  else expect(screen.queryByTestId("new-chat-landing-harness-fallback")).toBeNull();
});

describe.each(["claude", "codex", "copilot"] as const)("a signed-out %s", (program) => {
  const harness = `${program}-native`;

  it.each([
    ["no connection", null, false],
    ["the project's connection", { passthrough_families: [] }, true],
    ["one that passes the own login through", { passthrough_families: [program] }, false],
  ])("can be picked with %s: see the last value", (_name, connection, usable) => {
    report(200, { harnesses: [] });
    const binding = { source: "managed", connection_id: "c1", enforce: true };
    projectConfig = { connections: connection ? { [program]: binding } : {} };
    connections = connection ? [{ id: "c1", ...connection }] : [];
    setHost({ ...READY, [harness]: "needs-auth" } as Host["configured_harnesses"]);
    open(SPARE);
    openPicker();

    const row = screen.getByTestId(`new-chat-landing-agent-${harness}`);
    expect(row.getAttribute("aria-disabled") === "true").toBe(!usable);
    const badge = within(row).queryByTestId(`new-chat-landing-agent-warning-${harness}`);
    expect(badge === null).toBe(usable);
  });
});

it.each([
  ["claude-native", "Claude authentication on laptop — run claude auth login"],
  ["codex-native", "Codex authentication on laptop — run codex login"],
  ["copilot-native", "GitHub Copilot authentication on laptop — run copilot login"],
  [COPILOT_ACP, "GitHub Copilot authentication on laptop — run copilot login"],
])("says how to sign in to %s", async (harness, words) => {
  report(200, { harnesses: [] });
  setHost({ ...READY, [harness]: "needs-auth" } as Host["configured_harnesses"]);
  open(SPARE);
  openPicker();

  fireEvent.focus(screen.getByTestId(`new-chat-landing-agent-warning-${harness}`));
  await waitFor(() =>
    expect(screen.getByRole("tooltip")).toHaveTextContent(`needs ${words} on that machine.`),
  );
});

it("opens the sign-in dialog of the Copilot terminal for every Copilot", () => {
  const agent = (harness: string) => testAgent("a", "a", { display_name: "Mine", harness });
  expect(setupAgent(agent("copilot-native"))).toMatchObject({ harness: "copilot-native" });
  expect(setupAgent(agent("copilot"))).toEqual({
    harness: "copilot",
    displayName: "GitHub Copilot (SDK)",
  });
  expect(setupAgent(agent(COPILOT_ACP))?.displayName).toBe("Copilot ACP");
  expect(setupAgent(agent("codex"))).toBeFalsy();
});

it("lists GitHub Copilot in the main group with Claude Code and Codex", () => {
  setHost(READY);
  open("claude-native");
  fireEvent.pointerDown(screen.getByTestId("new-chat-landing-agent-select"), { button: 0 });

  for (const harness of ["claude-native", "codex-native", "copilot-native"]) {
    expect(screen.getByTestId(`new-chat-landing-agent-${harness}`)).toBeTruthy();
  }
  expect(screen.queryByTestId(`new-chat-landing-agent-${COPILOT_ACP}`)).toBeNull();
});

it.each([
  ["claude-native", null],
  ["claude-sdk", "version only"],
  ["codex-native", null],
  ["codex", null],
  ["copilot-native", null],
  ["copilot", null],
  ["acp:copilot-cli", null],
])("takes the sentence of %s from the state that it explains", (harness, only) => {
  const row = harnessReportRow({ cannot_start: SENTENCE });
  const said = (reason: string | null) => refusalOf(harness, reason, row);

  // The Claude SDK brings its own program, so only an old one of the host is about it.
  expect(said("binary-missing")).toBe(only ? null : SENTENCE);
  for (const reason of ["version-too-low", "cli-unresponsive"]) {
    expect(said(reason)).toBe(SENTENCE);
  }
  // Not set up: a missing sign-in or psmux, except for an ACP agent's command.
  expect(said("unconfigured")).toBe(harness.startsWith("acp:") ? SENTENCE : null);
  for (const reason of ["needs-auth", "tmux-unavailable", null]) expect(said(reason)).toBeNull();
});

it("reads the terminal's own row of an older host", async () => {
  const ran = { installed_version: "1.0.81", status: "too-old" as const, cannot_start: SENTENCE };
  reportFor("copilot-native", { cannot_start: null, terminal: ran });
  setHost({ ...READY, "copilot-native": "version-too-low" });
  open("copilot-native");

  await waitFor(() => expect(fallback()).toHaveTextContent(SHOWN));
});

it.each([
  ["a host that predates the report", true, 409],
  ["a server without the report", false, 404],
])("keeps the usual words on %s", async (_name, repair, status) => {
  report(status, { code: "harness_report_unsupported" });
  setHost({ ...READY, "copilot-native": "version-too-low" });
  open(SPARE, repair);
  openPicker();

  fireEvent.focus(screen.getByTestId("new-chat-landing-agent-warning-copilot-native"));
  await waitFor(() =>
    expect(screen.getByRole("tooltip")).toHaveTextContent(
      "GitHub Copilot has an outdated CLI on laptop",
    ),
  );
});

it("says it beside Set up when a picked harness stops working", async () => {
  reportFor("copilot-native");
  setHost(READY);
  const { rerender } = open(SPARE);
  openPicker();
  fireEvent.click(screen.getByTestId("new-chat-landing-agent-copilot-native"));

  setHost({ ...READY, "copilot-native": "version-too-low" });
  rerender(newChat(true));

  await waitFor(() => expect(warning()).toHaveTextContent(SHOWN));
  expect(screen.getByTestId("new-chat-landing-harness-setup")).toBeInTheDocument();
});

const REFUSED = "Pi is not available on Windows yet. Choose another agent.";

it.each([
  ["needs setup", {}, "Pi isn't configured on laptop"],
  [
    "not supported on Windows",
    { "unavailable:pi": true, "unavailable:pi-native": true },
    `On laptop: ${REFUSED}`,
  ],
])("lists a harness that can't start as %s", async (label, extra, tooltip) => {
  reportFor("pi-native", { cannot_start: null });
  setHost({ ...READY, "pi-native": false, ...extra } as Host["configured_harnesses"]);
  open(SPARE, true);
  openPicker();

  expect(screen.getByTestId("new-chat-landing-agent-pi-native")).toHaveAttribute(
    "aria-disabled",
    "true",
  );
  const mark = screen.getByTestId("new-chat-landing-agent-warning-pi-native");
  expect(mark).toHaveAccessibleName(label);
  fireEvent.focus(mark);
  await waitFor(() => expect(screen.getByRole("tooltip")).toHaveTextContent(tooltip));
});

it("offers no setup for a picked harness that the host's system can't run", async () => {
  setHost({ ...READY, "pi-native": true });
  const { rerender } = open(SPARE, true);
  openPicker();
  fireEvent.click(screen.getByTestId("new-chat-landing-agent-pi-native"));

  const refused = { "pi-native": false, "unavailable:pi": true, "unavailable:pi-native": true };
  setHost({ ...READY, ...refused });
  rerender(newChat(true));

  await waitFor(() => expect(warning()).toHaveTextContent(REFUSED));
  expect(screen.queryByTestId("new-chat-landing-harness-setup")).toBeNull();
});

it("lets a person leave an agent's SDK that the host's system can't run", () => {
  setHost({ ...READY, "claude-sdk": true, pi: false, "unavailable:pi": true });
  writeLastHarness("polly", "pi");
  open("polly");
  openPicker();
  fireEvent.click(screen.getByTestId("new-chat-landing-agent-config-polly"));

  const choice = (sdk: string) => screen.getByTestId(`new-chat-landing-harness-${sdk}`);
  expect(choice("pi")).toHaveTextContent("not supported on Windows");
  expect(choice("pi")).toHaveAttribute("aria-checked", "true");
  expect(choice("claude-sdk")).not.toHaveAttribute("aria-disabled");
  fireEvent.click(choice("claude-sdk"));
  expect(choice("claude-sdk")).toHaveAttribute("aria-checked", "true");

  expect(choice("pi")).toHaveAttribute("aria-disabled", "true");
  fireEvent.click(choice("pi"));
  expect(choice("pi")).toHaveAttribute("aria-checked", "false");
});
