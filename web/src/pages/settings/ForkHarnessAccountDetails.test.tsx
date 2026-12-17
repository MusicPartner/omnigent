// The credential card and Model connections section of the Copilot and ACP harness pages (fork
// feature). The host, its account probe, the managed connections and the setup catalog are stubbed.

import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { TooltipProvider } from "@/components/ui/tooltip";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ManagedConnection } from "@/lib/connectionsApi";
import type { SetupStepWire } from "@/lib/agentLabels";
import type { HarnessAccount, HarnessStartup, Host } from "@/hooks/useHosts";
import {
  reportIdForHarness,
  type HarnessReportRow,
  type HarnessVersionView,
} from "@/lib/harnessReport";
import { SettingsHarnessesSection } from "./SettingsHarnessesSection";

vi.mock("@/hooks/useMcpServerTools", () => ({
  useMcpServerTools: () => ({ isPending: true }),
}));

vi.mock("@/hooks/useCuratedOutHarnesses", () => ({
  useCuratedOutHarnesses: () => new Set<string>(),
}));

vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => ({
    databricks_features: true,
    features: { harness_install: true },
    installable_harnesses: [],
  }),
}));

vi.mock("@/shell/NewChatDialog", () => ({
  ComposerAgentIcon: () => <span data-testid="agent-icon" />,
}));

const STARTUP: HarnessStartup = {
  command: "copilot",
  resolved_path: "/opt/bin/copilot",
  command_source: "config",
  arg_count: 0,
  args: [],
  configured_command: "copilot",
  configured_args: [],
  environment: { inherit: true, variables: {}, unset: [] },
  session_mcp_servers: [],
};

let hosts: Host[] = [];
vi.mock("@/hooks/useHosts", async (importActual) => ({
  ...(await importActual()),
  useHosts: () =>
    useQuery({
      queryKey: ["hosts", "fork-account-details"],
      queryFn: () => Promise.resolve(hosts),
      initialData: hosts,
    }),
  useHarnessStartup: () => ({ data: STARTUP, error: null, isPending: false }),
  useRefreshHarnessAccounts: () => ({ data: undefined, isPending: false }),
}));

// The harness version report: a footer per report id, none by default.
let versions: Record<string, HarnessVersionView> = {};
vi.mock("@/hooks/useHarnessReport", () => ({
  useHarnessVersions: () => ({
    enabled: true,
    hidden: false,
    checking: false,
    checkedAt: null,
    checkWarning: null,
    checkForUpdates: () => {},
    forHarness: (harness: string) => versions[reportIdForHarness(harness)] ?? null,
  }),
}));

function versionView(
  harness: string,
  display: string,
  row: Partial<HarnessReportRow> = {},
): HarnessVersionView {
  return {
    row: {
      harness,
      display,
      installed_version: "1.0.0",
      minimum_version: null,
      latest_version: null,
      latest_source: null,
      latest_error: null,
      status: "ok",
      can_update: false,
      ...row,
    },
    updating: false,
    busy: null,
    failure: null,
    onUpdate: () => {},
    onUpdateAnyway: () => {},
  };
}

const PASSTHROUGH_NOTE =
  "Passthrough model connections can't use this sign-in. They read only Copilot's apps.json or hosts.json.";

let setupSteps: Record<string, SetupStepWire[]> = {};
vi.mock("@/lib/agentLabels", async (importActual) => ({
  ...(await importActual()),
  useHarnessSetupSteps: () => setupSteps,
  useAcpHarnessIds: () => new Set(["grok"]),
}));

// The Connections state: `null` when the route is absent, `undefined` while loading.
let connections: ManagedConnection[] | null | undefined = [];
let connectionsEnabled = true;
vi.mock("@/hooks/useConnections", async (importActual) => ({
  ...(await importActual()),
  useConnectionsEnabled: () => connectionsEnabled,
  useManagedConnections: () => ({
    data: connections,
    isPending: connections === undefined,
    isError: false,
  }),
}));

afterEach(() => {
  cleanup();
  hosts = [];
  setupSteps = {};
  versions = {};
  connections = [];
  connectionsEnabled = true;
});

function renderAt(path: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <TooltipProvider>
        <MemoryRouter initialEntries={[path]}>
          <SettingsHarnessesSection />
        </MemoryRouter>
      </TooltipProvider>
    </QueryClientProvider>,
  );
}

// Radix Tabs activate on focus; jsdom's synthetic click doesn't move focus. A page without
// tabs shows its settings directly.
function openSettingsTab() {
  const tab = screen.queryByRole("tab", { name: "Settings" });
  if (!tab) return;
  fireEvent.focus(tab);
  fireEvent.click(tab);
}

function providersAccount(
  ...rows: { id: string; label: string; auth_type: string }[]
): HarnessAccount {
  return { kind: "providers", providers: rows };
}

const APPS_SIGN_IN = {
  id: "github:apps.json",
  label: "GitHub account example-user",
  auth_type: "apps.json",
};
const STORE_SIGN_IN = {
  id: "github:credential-store:example-user",
  label: "GitHub account example-user",
  auth_type: "credential store, passthrough cannot use it",
};
const ENV_SIGN_IN = {
  id: "github:env:GH_TOKEN",
  label: "GitHub sign-in (GH_TOKEN)",
  auth_type: "environment, passthrough cannot use it",
};
const LOCAL_MODEL = {
  id: "byok:Local model",
  label: "Local model · openai · localhost",
  auth_type: "no_key",
};

function host(overrides: Partial<Host>): Host {
  return {
    host_id: "h1",
    name: "my-laptop",
    owner: "me",
    status: "online",
    configured_harnesses: {},
    ...overrides,
  };
}

function connection(overrides: Partial<ManagedConnection>): ManagedConnection {
  return {
    id: "c1",
    name: "Team gateway",
    scope: "personal",
    gateway_url: "https://gateway.example.test",
    backend: "archestra",
    route: "",
    models: [],
    harnesses: ["copilot"],
    passthrough_families: [],
    api_key: "****abcd",
    passthrough_key: null,
    budget_key: null,
    ...overrides,
  };
}

describe("Copilot SDK page", () => {
  it("says the GitHub sign-in is in apps.json, and lists the Copilot models", () => {
    hosts = [
      host({
        configured_harnesses: { copilot: true },
        harness_accounts: {
          copilot: providersAccount(APPS_SIGN_IN, LOCAL_MODEL),
        },
      }),
    ];
    renderAt("/settings/harnesses/copilot");
    openSettingsTab();

    expect(screen.getByText("Signed in to GitHub as example-user (apps.json)")).toBeTruthy();
    expect(
      screen.getByText("Copilot's own models: Local model · openai · localhost (no key)"),
    ).toBeTruthy();
  });

  it("says a credential-store sign-in is signed in, and notes passthrough can't use it only when a passthrough connection serves Copilot", () => {
    hosts = [
      host({
        configured_harnesses: { copilot: true },
        harness_accounts: { copilot: providersAccount(STORE_SIGN_IN) },
      }),
    ];
    connections = [connection({ passthrough_families: [] })];
    renderAt("/settings/harnesses/copilot");
    openSettingsTab();

    expect(screen.getByText("Signed in to GitHub as example-user (credential store)")).toBeTruthy();
    expect(screen.queryByText(PASSTHROUGH_NOTE)).toBeNull();
    cleanup();

    connections = [connection({ passthrough_families: ["copilot"] })];
    renderAt("/settings/harnesses/copilot");
    openSettingsTab();
    expect(screen.getByText(PASSTHROUGH_NOTE)).toBeTruthy();
  });

  it("says a machine with only an environment token is signed in through the environment", () => {
    hosts = [
      host({
        configured_harnesses: { copilot: true },
        harness_accounts: { copilot: providersAccount(ENV_SIGN_IN) },
      }),
    ];
    renderAt("/settings/harnesses/copilot");
    openSettingsTab();

    expect(screen.getByText("Signed in to GitHub through an environment variable")).toBeTruthy();
  });

  it("warns 'Not signed in to GitHub' instead of showing Configured when no sign-in is listed", () => {
    hosts = [
      host({
        configured_harnesses: { copilot: true },
        harness_accounts: { copilot: providersAccount() },
      }),
    ];
    renderAt("/settings/harnesses/copilot");
    openSettingsTab();

    // The page header and the credential card both carry the status.
    expect(screen.getAllByText("Not signed in to GitHub")).toHaveLength(2);
    expect(
      screen.getByText(
        "Sign in to GitHub Copilot on my-laptop, or use a model connection that has its own key.",
      ),
    ).toBeTruthy();
    expect(screen.queryByText("Configured")).toBeNull();
    expect(screen.getAllByText("Not signed in to GitHub")[0].className).toContain("amber");
  });

  it("says 'Not reported' instead of Configured when the host reports no Copilot account", () => {
    hosts = [host({ configured_harnesses: { copilot: true } })];
    renderAt("/settings/harnesses/copilot");
    openSettingsTab();

    expect(
      screen.getByText(
        "Not reported by my-laptop. Update Omnigent on my-laptop to see its GitHub sign-in.",
      ),
    ).toBeTruthy();
    expect(screen.getAllByText("Not reported")).toHaveLength(2);
    expect(screen.queryByText("Configured")).toBeNull();
  });

  it("keeps Configured, with a count of its own models, when a sign-in exists", () => {
    hosts = [
      host({
        configured_harnesses: { copilot: true },
        harness_accounts: { copilot: providersAccount(APPS_SIGN_IN, LOCAL_MODEL) },
      }),
    ];
    renderAt("/settings/harnesses/copilot");

    expect(screen.getByText("Configured")).toBeTruthy();
    expect(screen.getByText("· GitHub account example-user · 1 own model")).toBeTruthy();
  });

  it("names an environment sign-in by its kind in the header, never by its variable", () => {
    hosts = [
      host({
        configured_harnesses: { copilot: true },
        harness_accounts: { copilot: providersAccount(ENV_SIGN_IN) },
      }),
    ];
    renderAt("/settings/harnesses/copilot");

    expect(screen.getByText("· GitHub token from the environment")).toBeTruthy();
    expect(screen.queryByText(/GH_TOKEN/)).toBeNull();
  });

  it("shows an inference-key connection without a GitHub sign-in on this machine", () => {
    hosts = [host({ configured_harnesses: { copilot: true } })];
    connections = [connection({ name: "Team gateway" })];
    renderAt("/settings/harnesses/copilot");
    openSettingsTab();

    expect(screen.getByText("Model connections")).toBeTruthy();
    expect(screen.getByText("Team gateway")).toBeTruthy();
    expect(
      screen.getByText("Uses the connection's key. No GitHub sign-in needed on this machine."),
    ).toBeTruthy();
  });

  it("shows a passthrough connection as using the sign-in apps.json holds, in the plain style", () => {
    hosts = [
      host({
        configured_harnesses: { copilot: true },
        harness_accounts: { copilot: providersAccount(APPS_SIGN_IN) },
      }),
    ];
    connections = [connection({ passthrough_families: ["copilot"] })];
    renderAt("/settings/harnesses/copilot");
    openSettingsTab();

    const line = screen.getByText("Uses your own GitHub Copilot sign-in on my-laptop.");
    expect(line.parentElement?.className).not.toContain("amber");
    expect(screen.queryByText(PASSTHROUGH_NOTE)).toBeNull();
  });

  it("warns when no sign-in a passthrough connection can use was found", () => {
    hosts = [
      host({
        configured_harnesses: { copilot: true },
        harness_accounts: { copilot: providersAccount(STORE_SIGN_IN) },
      }),
    ];
    connections = [connection({ passthrough_families: ["copilot"] })];
    renderAt("/settings/harnesses/copilot");
    openSettingsTab();

    const line = screen.getByText(
      "Needs your own GitHub Copilot sign-in on my-laptop. No sign-in this connection can use was found.",
    );
    expect(line.parentElement?.className).toContain("amber");
  });

  it("warns when the machine does not report its sign-in for a passthrough connection", () => {
    hosts = [host({ configured_harnesses: { copilot: true } })];
    connections = [connection({ passthrough_families: ["copilot"] })];
    renderAt("/settings/harnesses/copilot");
    openSettingsTab();

    const line = screen.getByText(
      "Needs your own GitHub Copilot sign-in on my-laptop. This machine does not report its sign-in.",
    );
    expect(line.parentElement?.className).toContain("amber");
  });

  it("says no model connection serves Copilot when none lists it", () => {
    hosts = [host({ configured_harnesses: { copilot: true } })];
    connections = [connection({ harnesses: ["claude"] })];
    renderAt("/settings/harnesses/copilot");
    openSettingsTab();

    expect(screen.getByText("No model connections serve Copilot.")).toBeTruthy();
  });

  it("says connections aren't available when the server offers none", () => {
    hosts = [host({ configured_harnesses: { copilot: true } })];
    connectionsEnabled = false;
    renderAt("/settings/harnesses/copilot");
    openSettingsTab();

    expect(screen.getByText("Model connections aren't available on this server.")).toBeTruthy();
  });
});

describe("Copilot CLI page", () => {
  it("shows the Copilot account, not the generic ACP line", () => {
    hosts = [
      host({
        configured_harnesses: { "acp:copilot-cli": true },
        harness_accounts: { "acp:copilot-cli": providersAccount(APPS_SIGN_IN) },
      }),
    ];
    renderAt("/settings/harnesses/acp:copilot-cli");
    openSettingsTab();

    expect(screen.getByText("Signed in to GitHub as example-user (apps.json)")).toBeTruthy();
    expect(
      screen.queryByText("Model connections don't apply: this agent uses its own sign-in."),
    ).toBeNull();
  });
});

describe("ACP agents", () => {
  it("names a catalog agent's own sign-in command, and says connections don't apply", () => {
    setupSteps = {
      grok: [
        {
          kind: "auth",
          title: "Sign in to Grok Build",
          detail: "Grok Build manages its own credentials; sign in on the host.",
          action: "command",
          command: "grok login --device-auth",
          status_key: null,
        },
      ],
    };
    hosts = [host({ configured_harnesses: { grok: true } })];
    renderAt("/settings/harnesses/grok");
    openSettingsTab();

    expect(
      screen.getByText("Uses its own sign-in. Run grok login --device-auth on my-laptop."),
    ).toBeTruthy();
    expect(
      screen.getByText("Model connections don't apply: this agent uses its own sign-in."),
    ).toBeTruthy();
  });

  it("gives a user agent a generic sign-in line, since its command is the host's own", () => {
    hosts = [host({ configured_harnesses: { "acp:my-agent": true } })];
    renderAt("/settings/harnesses/acp:my-agent");
    openSettingsTab();

    expect(
      screen.getByText("Uses its own sign-in. Run the agent's sign-in command on my-laptop."),
    ).toBeTruthy();
    expect(
      screen.getByText("Model connections don't apply: this agent uses its own sign-in."),
    ).toBeTruthy();
  });

  it("titles a not-installed agent's card 'Sign-in' and says to install it first", () => {
    hosts = [host({ configured_harnesses: { grok: "binary-missing" } })];
    renderAt("/settings/harnesses/grok");

    expect(screen.getByText("Sign-in")).toBeTruthy();
    expect(screen.queryByText("Signed in")).toBeNull();
    expect(
      screen.getByText(
        "Uses its own sign-in. Install Grok first, then run its sign-in command on my-laptop.",
      ),
    ).toBeTruthy();
  });

  // The grid card's gear opens `?tab=settings`; an agent without an inventory has its own tabs.
  it.each([
    ["a catalog agent", "grok", { grok: true }],
    ["a user agent", "acp:my-agent", { "acp:my-agent": true }],
  ])("opens Settings, not MCP servers, for %s with ?tab=settings", (_label, harness, ready) => {
    hosts = [host({ configured_harnesses: ready })];
    renderAt(`/settings/harnesses/${harness}?tab=settings`);

    expect(screen.getByText("Startup configuration")).toBeTruthy();
    expect(screen.queryByText("Omnigent passes no MCP servers to this agent.")).toBeNull();
  });

  it("opens MCP servers on a configured agent's page without ?tab=settings", () => {
    hosts = [host({ configured_harnesses: { grok: true } })];
    renderAt("/settings/harnesses/grok");

    expect(screen.getByText("Omnigent passes no MCP servers to this agent.")).toBeTruthy();
  });
});

describe("Harnesses grid", () => {
  it("lists the Copilot CLI as not reported on an older host, with no version footer", () => {
    hosts = [host({ configured_harnesses: { "claude-native": true } })];
    versions = {
      "acp:copilot-cli": versionView("acp:copilot-cli", "Copilot CLI"),
      claude: versionView("claude", "Claude"),
    };
    renderAt("/settings/harnesses");

    const cliCard = screen.getByTestId("harness-card-acp:copilot-cli");
    expect(within(cliCard).getByText("GitHub Copilot CLI")).toBeTruthy();
    expect(within(cliCard).getByText("Not reported by this machine")).toBeTruthy();
    // Only Claude's footer is shown.
    expect(screen.getAllByText("Installed 1.0.0")).toHaveLength(1);
    expect(within(cliCard).queryByText("Installed 1.0.0")).toBeNull();
  });

  it("keeps a card's version buttons outside the card's link", () => {
    hosts = [host({ configured_harnesses: { "claude-native": true } })];
    versions = { claude: versionView("claude", "Claude", { can_update: true }) };
    renderAt("/settings/harnesses");

    const link = screen.getByTestId("harness-card-claude-native");
    expect(link.tagName).toBe("A");
    const update = screen.getByRole("button", { name: "Update Claude" });
    expect(link.contains(update)).toBe(false);
    expect(update.closest("a")).toBeNull();
  });
});

describe("Claude page", () => {
  it("shows no Model connections section", () => {
    hosts = [host({ configured_harnesses: { "claude-native": true } })];
    renderAt("/settings/harnesses/claude-native");
    openSettingsTab();

    expect(screen.queryByText("Model connections")).toBeNull();
  });
});
