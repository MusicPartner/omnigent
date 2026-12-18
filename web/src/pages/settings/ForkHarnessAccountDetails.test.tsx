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
let startup = STARTUP;

let hosts: Host[] = [];
vi.mock("@/hooks/useHosts", async (importActual) => ({
  ...(await importActual()),
  useHosts: () =>
    useQuery({
      queryKey: ["hosts", "fork-account-details"],
      queryFn: () => Promise.resolve(hosts),
      initialData: hosts,
    }),
  useHarnessStartup: () => ({ data: startup, error: null, isPending: false }),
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
  startup = STARTUP;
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

    expect(screen.getByText("Signed in to GitHub as example-user (apps.json).")).toBeTruthy();
    expect(
      screen.getByText(
        "Copilot has 1 model of its own: Local model · openai · localhost (does not require an API key).",
      ),
    ).toBeTruthy();
  });

  it("does not warn about a credential-store sign-in when the connection uses a key", () => {
    hosts = [
      host({
        configured_harnesses: { copilot: true },
        harness_accounts: { copilot: providersAccount(STORE_SIGN_IN) },
      }),
    ];
    connections = [connection({ passthrough_families: [] })];
    renderAt("/settings/harnesses/copilot");
    openSettingsTab();

    expect(
      screen.getByText("Signed in to GitHub as example-user (credential store)."),
    ).toBeTruthy();
    expect(screen.queryByText(/connections? needs? attention/)).toBeNull();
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

    expect(screen.getByText("Signed in to GitHub through GH_TOKEN.")).toBeTruthy();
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
    expect(screen.getByText("copilot login", { selector: "code" })).toBeTruthy();
    expect(screen.queryByText("Configured")).toBeNull();
    expect(screen.getAllByText("Not signed in to GitHub")[0].className).toContain("amber");
  });

  it("shows a neutral sign-in status when the machine reports no Copilot account", () => {
    hosts = [host({ configured_harnesses: { copilot: true } })];
    renderAt("/settings/harnesses/copilot");
    openSettingsTab();

    expect(
      screen.getByText(
        "Not reported by my-laptop. Update Omnigent on my-laptop to see its GitHub sign-in.",
      ),
    ).toBeTruthy();
    const statuses = screen.getAllByText("Sign-in not reported");
    expect(statuses).toHaveLength(2);
    expect(statuses.every((status) => !status.className.includes("amber"))).toBe(true);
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

    const configured = screen.getByText("Configured");
    expect(configured.parentElement).toHaveTextContent(
      "Configured · GitHub account example-user (1 model of its own)",
    );
  });

  it("names an environment sign-in by its kind in the header, never by its variable", () => {
    hosts = [
      host({
        configured_harnesses: { copilot: true },
        harness_accounts: { copilot: providersAccount(ENV_SIGN_IN) },
      }),
    ];
    renderAt("/settings/harnesses/copilot");

    expect(screen.getByText("GitHub token from the environment")).toBeTruthy();
    expect(screen.queryByText(/GH_TOKEN/)).toBeNull();
  });

  it("shows an inference-key connection without a GitHub sign-in on this machine", () => {
    hosts = [
      host({
        configured_harnesses: { copilot: true },
        harness_accounts: { copilot: providersAccount() },
      }),
    ];
    connections = [connection({ name: "Team gateway" })];
    renderAt("/settings/harnesses/copilot");
    openSettingsTab();

    expect(screen.getByText("Model connections")).toBeTruthy();
    expect(screen.getByText("Team gateway")).toBeTruthy();
    expect(
      screen.getByText("Uses the inference API key. No GitHub sign-in needed on this machine."),
    ).toBeTruthy();
    expect(screen.getByText("Not signed in to GitHub. Works through Team gateway.")).toBeTruthy();
    const statuses = screen.getAllByText("Not signed in to GitHub");
    expect(statuses.every((status) => !status.className.includes("amber"))).toBe(true);
    expect(screen.queryByText("copilot login", { selector: "code" })).toBeNull();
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
    expect(screen.queryByText(/connections? needs? attention/)).toBeNull();
  });

  it.each([
    [1, "1 connection needs attention"],
    [2, "2 connections need attention"],
  ])("counts %i blocked connections and puts the remedy inside each card", (count, summary) => {
    hosts = [
      host({
        configured_harnesses: { copilot: true },
        harness_accounts: { copilot: providersAccount(STORE_SIGN_IN) },
      }),
    ];
    connections = Array.from({ length: count }, (_, index) =>
      connection({
        id: `c${index}`,
        name: `Personal gateway ${index + 1}`,
        passthrough_families: ["copilot"],
      }),
    );
    renderAt("/settings/harnesses/copilot");
    expect(screen.getByText(summary)).toBeTruthy();
    openSettingsTab();

    const cards = screen.getAllByRole("listitem");
    expect(cards).toHaveLength(count);
    for (const card of cards) {
      expect(card.className).toContain("amber");
      expect(card.textContent).toContain("It is in the credential store.");
      expect(card.textContent).toContain("apps.json or hosts.json");
      expect(within(card).getByText("copilot login", { selector: "code" })).toBeTruthy();
    }
  });

  it("keeps an unreported passthrough sign-in neutral and points to an update", () => {
    hosts = [host({ configured_harnesses: { copilot: true } })];
    connections = [connection({ passthrough_families: ["copilot"] })];
    renderAt("/settings/harnesses/copilot");
    openSettingsTab();

    const line = screen.getByText(
      "Needs your own GitHub Copilot sign-in on my-laptop. Update Omnigent on my-laptop to check it.",
    );
    expect(line.parentElement?.className).not.toContain("amber");
    expect(screen.queryByText(/connections? needs? attention/)).toBeNull();
  });

  it("says no model connection serves Copilot when none lists it", () => {
    hosts = [host({ configured_harnesses: { copilot: true } })];
    connections = [connection({ harnesses: ["claude"] })];
    renderAt("/settings/harnesses/copilot");
    openSettingsTab();

    expect(screen.getByText(/No model connections serve Copilot/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Settings > Model connections" })).toHaveAttribute(
      "href",
      "/settings/connections",
    );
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

    expect(screen.getByText("Signed in to GitHub as example-user (apps.json).")).toBeTruthy();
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

    expect(screen.getByText("Uses its own sign-in")).toBeTruthy();
    const command = screen.getByText("grok login --device-auth", { selector: "code" });
    expect(command.parentElement?.textContent).toBe(
      "To switch accounts, run grok login --device-auth on my-laptop.",
    );
    expect(
      screen.getByText("Model connections don't apply: this agent uses its own sign-in."),
    ).toBeTruthy();
  });

  it("gives a user agent a generic sign-in line, since its command is the host's own", () => {
    hosts = [host({ configured_harnesses: { "acp:my-agent": true } })];
    renderAt("/settings/harnesses/acp:my-agent");
    openSettingsTab();

    expect(
      screen.getByText("Run the agent's sign-in command on my-laptop to switch accounts."),
    ).toBeTruthy();
    expect(
      screen.getByText("Model connections don't apply: this agent uses its own sign-in."),
    ).toBeTruthy();
  });

  it.each([true, "needs-auth"] as const)(
    "shows unresolved startup commands when readiness is %s",
    (readiness) => {
      startup = { ...STARTUP, resolved_path: null };
      hosts = [host({ configured_harnesses: { "acp:my-agent": readiness } })];
      renderAt("/settings/harnesses/acp:my-agent?tab=settings");

      expect(screen.queryByText("Configured")).toBeNull();
      expect(screen.getByText("Executable not found.").className).toContain("amber");
      if (readiness === "needs-auth") {
        expect(screen.getAllByText("Not signed in")).toHaveLength(2);
        expect(screen.getByRole("button", { name: /Show sign-in steps/ })).toBeTruthy();
      } else {
        expect(screen.getByText("Executable not found").className).toContain("amber");
      }
    },
  );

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

    expect(screen.getByRole("tablist").getAttribute("data-variant")).toBe("line");
    expect(screen.getByRole("tab", { name: "MCP servers · 0" })).toBeTruthy();
    const panel = within(screen.getByRole("tabpanel", { name: "MCP servers · 0" }));
    expect(panel.getByRole("heading", { name: "Passed by Omnigent" })).toBeTruthy();
    expect(panel.getByText("Omnigent passes no MCP servers to this agent.")).toBeTruthy();
  });
});

describe("Harnesses grid", () => {
  it("describes ACP agents once and separates the configured status, account, and plan", () => {
    hosts = [
      host({
        configured_harnesses: { grok: true, "acp:my-agent": true },
        harness_accounts: {
          grok: { kind: "subscription", email: "person@example.test", plan: "plus" },
        },
      }),
    ];
    renderAt("/settings/harnesses");

    const acp = within(screen.getByTestId("harness-acp-rows"));
    expect(acp.getByText(/Coding agents you can run through Omnigent/)).toBeTruthy();
    expect(acp.queryByText(/Agent Client Protocol/)).toBeNull();
    const grok = within(acp.getByTestId("harness-card-grok"));
    expect(grok.getByText("Configured").parentElement).toHaveTextContent(
      "Configured · person@example.test · plus",
    );
  });

  it("keeps the native account separator and names the ACP sign-in problem", () => {
    hosts = [
      host({
        configured_harnesses: { "codex-native": true, grok: "needs-auth" },
        harness_accounts: {
          codex: { kind: "chatgpt", email: "person@example.test", plan: "plus" },
        },
      }),
    ];
    renderAt("/settings/harnesses");

    const codex = within(screen.getByTestId("harness-card-codex-native"));
    expect(codex.getByText("Configured").nextElementSibling?.textContent).toBe(
      "· person@example.test · plus",
    );
    expect(within(screen.getByTestId("harness-card-grok")).getByText("Not signed in")).toBeTruthy();
  });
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
