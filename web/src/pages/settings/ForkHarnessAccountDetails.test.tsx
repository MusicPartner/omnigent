// The credential card on the Copilot and ACP harness pages.

import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useQuery } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { SetupStepWire } from "@/lib/agentLabels";
import type { HarnessAccount, HarnessStartup, Host } from "@/hooks/useHosts";
import {
  reportIdForHarness,
  type HarnessReportRow,
  type HarnessVersionView,
} from "@/lib/harnessReport";
import { renderAt } from "@/test/forkHarnessPage";

vi.mock("@/hooks/useMcpServerTools", () => ({
  useMcpServerTools: () => ({ isPending: true }),
}));

vi.mock("@/hooks/useCuratedOutHarnesses", () => ({
  useCuratedOutHarnesses: () => new Set<string>(),
}));

// Whether the server offers the buttons that install and update.
let repair = true;
vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => ({
    databricks_features: true,
    features: { harness_install: repair },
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

let connections: { name: string; passthrough_families: string[] }[] | null = null;
vi.mock("@/hooks/useConnections", () => ({
  useManagedConnections: (enabled: boolean) => ({ data: connections, isPending: !enabled }),
}));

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
    forHarness: (harness: string) =>
      repair ? (versions[reportIdForHarness(harness)] ?? null) : null,
  }),
  useHarnessReport: () => ({
    data: { harnesses: Object.values(versions).map((version) => version.row) },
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

afterEach(() => {
  cleanup();
  hosts = [];
  connections = null;
  setupSteps = {};
  startup = STARTUP;
  versions = {};
  repair = true;
});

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

const APPS_SENTENCE = "Signed in to GitHub as example-user.";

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

describe("GitHub Copilot page", () => {
  it("says who is signed in, and ignores the models an older host reports", () => {
    hosts = [
      host({
        configured_harnesses: { "copilot-native": true },
        harness_accounts: { copilot: providersAccount(APPS_SIGN_IN, LOCAL_MODEL) },
      }),
    ];
    renderAt("/settings/harnesses/copilot-native");
    openSettingsTab();

    expect(screen.getByText(APPS_SENTENCE)).toBeTruthy();
    expect(screen.queryByText(/Local model/)).toBeNull();
  });

  it("reports a credential-store sign-in without a connection warning", () => {
    hosts = [
      host({
        configured_harnesses: { "copilot-native": true },
        harness_accounts: { copilot: providersAccount(STORE_SIGN_IN) },
      }),
    ];
    renderAt("/settings/harnesses/copilot-native");
    openSettingsTab();

    expect(screen.getByText("Signed in to GitHub as example-user.")).toBeTruthy();
    expect(screen.queryByText(/model connections|connections? needs? attention/i)).toBeNull();
  });

  it("says a machine with only an environment token is signed in through the environment", () => {
    hosts = [
      host({
        configured_harnesses: { "copilot-native": true },
        harness_accounts: { copilot: providersAccount(ENV_SIGN_IN) },
      }),
    ];
    renderAt("/settings/harnesses/copilot-native");
    openSettingsTab();

    expect(screen.getByText("Signed in to GitHub with a token from the environment.")).toBeTruthy();
  });

  it("explains when a GitHub sign-in is needed on a host that calls it ready", () => {
    hosts = [
      host({
        configured_harnesses: { "copilot-native": true },
        harness_accounts: { copilot: providersAccount() },
      }),
    ];
    renderAt("/settings/harnesses/copilot-native");
    openSettingsTab();

    const [status] = screen.getAllByText("Configured");
    expect(status?.parentElement?.textContent).toBe("Configured");
    const command = screen.getByText("copilot login", { selector: "code" });
    expect(command.parentElement?.textContent).toBe(
      "Sign-in is only needed for Copilot's GitHub models and connections that use your own sign-in. To sign in, run copilot login on my-laptop.",
    );
  });

  it("shows a neutral sign-in status when the machine reports no Copilot account", () => {
    hosts = [host({ configured_harnesses: { "copilot-native": true } })];
    renderAt("/settings/harnesses/copilot-native");
    openSettingsTab();

    expect(
      screen.getByText(
        "Not reported by my-laptop. Update Omnigent on my-laptop to see its GitHub sign-in.",
      ),
    ).toBeTruthy();
    expect(screen.getByText("Sign-in not reported").className).not.toContain("amber");
    expect(screen.queryByText("Configured")).toBeNull();
  });

  it("keeps Configured, with the account, when a sign-in exists", () => {
    hosts = [
      host({
        configured_harnesses: { "copilot-native": true },
        harness_accounts: { copilot: providersAccount(APPS_SIGN_IN, LOCAL_MODEL) },
      }),
    ];
    renderAt("/settings/harnesses/copilot-native");

    const configured = screen.getByText("Configured");
    expect(configured.parentElement).toHaveTextContent("Configured · GitHub account example-user");
  });

  it("names an environment sign-in by its kind in the header, never by its variable", () => {
    hosts = [
      host({
        configured_harnesses: { "copilot-native": true },
        harness_accounts: { copilot: providersAccount(ENV_SIGN_IN) },
      }),
    ];
    renderAt("/settings/harnesses/copilot-native");

    expect(screen.getByText("GitHub token from the environment")).toBeTruthy();
    expect(screen.queryByText(/GH_TOKEN/)).toBeNull();
  });
});

describe.each([
  ["copilot-native", "copilot"],
  ["copilot", "copilot"],
  ["acp:copilot-cli", "acp:copilot-cli"],
  ["acp:copilot-cli--review", "acp:copilot-cli"],
])("Switch account on the page of %s", (harness, accountKey) => {
  function show(row: typeof APPS_SIGN_IN, overrides: Partial<Host> = {}) {
    hosts = [
      host({
        configured_harnesses: { [harness]: true },
        harness_login_supported: true,
        harness_accounts: {
          [accountKey]: providersAccount({
            ...row,
            auth_type: `${row.auth_type}, used by sessions`,
          }),
        },
        ...overrides,
      }),
    ];
    renderAt(`/settings/harnesses/${harness}?tab=settings`);
  }
  const button = () => screen.queryByRole("button", { name: /Switch account/ });
  const card = () => screen.getByText("GitHub sign-in").closest("section")!;

  it("asks before it signs the account out", async () => {
    show(STORE_SIGN_IN);
    await waitFor(() => expect(button()).toBeTruthy());
    expect(within(card()).queryByText("Configured")).toBeNull();
    fireEvent.click(button()!);

    const dialog = await screen.findByRole("dialog", { name: /^Switch .* account\?$/ });
    expect(dialog).toHaveTextContent("example-user");
    expect(within(dialog).getByRole("button", { name: "Sign out and switch" })).toBeEnabled();
  });

  it.each([
    ["no account", null],
    // The Copilot program does not read this file, so there is nothing to sign out.
    ["only a sign-in file", APPS_SIGN_IN],
    [
      "a token that GitHub refused",
      { ...ENV_SIGN_IN, auth_type: "environment, refused by GitHub" },
    ],
  ])("offers the sign-in instead with %s", async (_case, row) => {
    show(
      row ?? APPS_SIGN_IN,
      row ? {} : { harness_accounts: { [accountKey]: providersAccount() } },
    );

    fireEvent.click(await screen.findByRole("button", { name: "Reconfigure" }));
    const dialog = await screen.findByRole("dialog", { name: /^Reconfigure/ });
    expect(within(dialog).getByRole("button", { name: "Authenticate" })).toBeEnabled();
    expect(within(dialog).getByText("Use a GitHub token instead")).toBeTruthy();
    expect(button()).toBeNull();
  });

  it("names the sign-in files where a connection uses them, and still switches the login", async () => {
    connections = [{ name: "Gateway", passthrough_families: ["copilot"] }];
    show(STORE_SIGN_IN);

    expect(await screen.findByText(/^Sessions on the model connection Gateway use/)).toBeTruthy();
    expect(button()).toBeEnabled();
  });

  it("is disabled, and says why, while a token goes before the login", async () => {
    show(ENV_SIGN_IN);

    await waitFor(() => expect(button()).toBeDisabled());
    expect(within(card()).queryByText("Configured")).toBeNull();
    expect(within(card()).getByText(/^The GH_TOKEN environment variable goes before/)).toBeTruthy();
    // A new token in Omnigent's settings would not go before the variable.
    expect(screen.queryByRole("button", { name: "Replace token" })).toBeNull();
  });

  it("takes a new token in place of the stored one that works", async () => {
    show({
      ...STORE_SIGN_IN,
      id: "github:setup-token",
      label: "GitHub token stored by omnigent setup",
      auth_type: "in the secret store",
    });

    const replace = await screen.findByRole("button", { name: "Replace token" });
    expect(button()).toBeDisabled();
    fireEvent.click(replace);
    const dialog = await screen.findByRole("dialog", { name: /^Replace the GitHub token of/ });
    expect(within(dialog).getByPlaceholderText("Paste a GitHub token")).toBeEnabled();
  });

  it.each([
    ["an older host", { harness_login_supported: false }, true],
    ["a server that doesn't set harnesses up", {}, false],
  ])("is not offered on %s", (_case, overrides, offered) => {
    repair = offered;
    show(STORE_SIGN_IN, overrides);

    expect(button()).toBeNull();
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

    expect(screen.getByText(APPS_SENTENCE)).toBeTruthy();
    expect(screen.queryByText(/model connections/i)).toBeNull();
  });
});

// The terminal reads the SDK's account; the ACP agent's is reported under its own id, also for
// a person's entry that starts the same program with other arguments.
describe.each([
  ["copilot-native", "copilot"],
  ["copilot", "copilot"],
  ["acp:copilot-cli", "acp:copilot-cli"],
  ["acp:copilot-cli--review", "acp:copilot-cli"],
])("the %s account line", (harness, accountKey) => {
  const SECOND_STORE = {
    ...STORE_SIGN_IN,
    id: "github:credential-store:second-login",
    label: "GitHub account second-login",
    auth_type: "credential store, passthrough cannot use it, used by sessions",
  };

  function withRows(...rows: (typeof APPS_SIGN_IN)[]) {
    hosts = [
      host({
        configured_harnesses: { [harness]: true },
        harness_accounts: { [accountKey]: providersAccount(...rows) },
      }),
    ];
  }

  const card = () => screen.getByTestId(`harness-card-${harness}`);

  it.each([
    ["one login in two places", [APPS_SIGN_IN, STORE_SIGN_IN], "GitHub account example-user"],
    ["an environment token", [ENV_SIGN_IN], "GitHub token from the environment"],
  ])("names %s once on the card, with nothing more to list", (_case, rows, label) => {
    withRows(...rows);
    renderAt("/settings/harnesses");

    expect(within(card()).getByText("Configured").parentElement).toHaveTextContent(
      `Configured · ${label}`,
    );
    expect(within(card()).queryByRole("button", { name: /more/ })).toBeNull();
  });

  const BOTH = ["second-login · in use without a model connection", "example-user"];

  it.each([
    ["keyboard focus", (more: HTMLElement) => fireEvent.focus(more)],
    ["hover", (more: HTMLElement) => fireEvent.pointerMove(more, { pointerType: "mouse" })],
    [
      "a tap",
      (more: HTMLElement) => {
        fireEvent.pointerDown(more, { pointerType: "touch" });
        fireEvent.click(more);
      },
    ],
  ])("lists both accounts in a tooltip on %s, staying on the grid", async (_way, open) => {
    withRows(APPS_SIGN_IN, SECOND_STORE, STORE_SIGN_IN);
    renderAt("/settings/harnesses");

    expect(within(card()).getByText("Configured").parentElement).toHaveTextContent(
      "Configured · GitHub account second-login +1 more",
    );
    open(within(card()).getByRole("button", { name: "+1 more account" }));

    const tooltip = await screen.findByRole("tooltip", {}, { timeout: 3000 });
    expect(
      within(tooltip)
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual(BOTH);
    // The click did not follow the card's link.
    expect(screen.getByTestId(`harness-card-${harness}`)).toBeTruthy();
  });

  it("closes the list on a second tap, staying on the grid", async () => {
    withRows(APPS_SIGN_IN, SECOND_STORE);
    renderAt("/settings/harnesses");
    const more = within(card()).getByRole("button", { name: "+1 more account" });
    const tap = () => {
      fireEvent.pointerDown(more, { pointerType: "touch" });
      fireEvent.pointerUp(more, { pointerType: "touch" });
      fireEvent.click(more);
    };

    tap();
    await screen.findByRole("tooltip", {}, { timeout: 3000 });
    tap();

    await waitFor(() => expect(screen.queryByRole("tooltip")).toBeNull());
    expect(card()).toBeTruthy();
  });

  it("never says which account is used when the host marks none", () => {
    withRows(APPS_SIGN_IN, { ...SECOND_STORE, auth_type: STORE_SIGN_IN.auth_type });
    renderAt(`/settings/harnesses/${harness}`);
    openSettingsTab();

    expect(screen.getByText("second-login")).toBeTruthy();
    expect(screen.queryByText(/in use/)).toBeNull();
  });

  it("shows a stored setup token only where sessions take it", () => {
    const setup = {
      id: "github:setup-token",
      label: "GitHub token stored by omnigent setup",
      auth_type: "in the secret store",
    };
    withRows(SECOND_STORE, setup);
    renderAt("/settings/harnesses");

    expect(within(card()).getByText("Configured").parentElement).toHaveTextContent(
      harness === "copilot"
        ? "Configured · GitHub token stored by omnigent setup +1 more"
        : "Configured · GitHub account second-login",
    );
  });

  it("lists both accounts on its page", () => {
    withRows(APPS_SIGN_IN, SECOND_STORE, STORE_SIGN_IN);
    renderAt(`/settings/harnesses/${harness}`);
    openSettingsTab();

    // The page lists the accounts itself, so its header line has no list of its own.
    expect(screen.queryByRole("button", { name: /more/ })).toBeNull();
    expect(screen.getByText("Signed in to GitHub:")).toBeTruthy();
    for (const line of BOTH) expect(screen.getByText(line)).toBeTruthy();
  });

  it.each([
    ["an environment token", [ENV_SIGN_IN], "with a token from the environment"],
    ["one login in two places", [APPS_SIGN_IN, STORE_SIGN_IN], "as example-user."],
  ])("describes %s on its page", (_case, rows, text) => {
    withRows(...rows);
    renderAt(`/settings/harnesses/${harness}`);
    openSettingsTab();

    expect(screen.getByText(text, { exact: false })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /more/ })).toBeNull();
  });

  it("names no account on the card when nobody is signed in to GitHub", () => {
    withRows(LOCAL_MODEL);
    renderAt("/settings/harnesses");

    expect(within(card()).getByText("Configured").parentElement?.textContent).toBe("Configured");
  });
});

it("shows a person's own Copilot entry the sign-in command of the built-in agent", async () => {
  setupSteps = {
    "acp:copilot-cli": [
      {
        kind: "auth",
        title: "Sign in to GitHub Copilot",
        detail: "Sign in on the host.",
        action: "command",
        command: "copilot login",
        status_key: "authed",
      },
    ],
  };
  hosts = [host({ configured_harnesses: { "acp:copilot-cli--review": "needs-auth" } })];
  renderAt("/settings/harnesses/acp:copilot-cli--review?tab=settings");

  fireEvent.click(screen.getByRole("button", { name: "Reconfigure" }));
  const dialog = await screen.findByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Authenticate" }));
  expect(within(dialog).getByText("copilot login")).toBeTruthy();
  expect(within(dialog).queryByText("omni setup")).toBeNull();
});

describe("ACP agents", () => {
  it("names a catalog agent's own sign-in command", () => {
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
    expect(screen.queryByText(/model connections/i)).toBeNull();
  });

  it("gives a user agent a generic sign-in line, since its command is the host's own", () => {
    hosts = [host({ configured_harnesses: { "acp:my-agent": true } })];
    renderAt("/settings/harnesses/acp:my-agent");
    openSettingsTab();

    expect(
      screen.getByText("Run the agent's sign-in command on my-laptop to switch accounts."),
    ).toBeTruthy();
    expect(screen.queryByText(/model connections/i)).toBeNull();
  });

  it.each([true, "needs-auth"] as const)(
    "shows unresolved startup commands when readiness is %s",
    (readiness) => {
      startup = { ...STARTUP, resolved_path: null };
      hosts = [host({ configured_harnesses: { "acp:my-agent": readiness } })];
      renderAt("/settings/harnesses/acp:my-agent?tab=settings");

      expect(screen.queryByText("Configured")).toBeNull();
      expect(screen.getByText("Executable not found.").className).toContain(
        "text-muted-foreground",
      );
      if (readiness === "needs-auth") {
        expect(screen.getAllByText("Not signed in")).toHaveLength(1);
        expect(screen.getByRole("button", { name: /^Reconfigure/ })).toBeTruthy();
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
    expect(panel.getByRole("heading", { name: "MCP servers from Omnigent" })).toBeTruthy();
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
    expect(acp.getByText(/Other coding agents you can run/)).toBeTruthy();
    expect(acp.queryByText(/Agent Client Protocol/)).toBeNull();
    expect(acp.getByText(/GitHub’s coding agent over ACP/)).toBeTruthy();
    const grok = within(acp.getByTestId("harness-card-grok"));
    expect(grok.getByText("Configured").parentElement).toHaveTextContent(
      "Configured · person@example.test · plus",
    );
  });

  it("says how to add an ACP agent", () => {
    hosts = [host({ configured_harnesses: { grok: true } })];
    renderAt("/settings/harnesses");

    const command = screen.getByText("omni setup", { selector: "code" });
    expect(command.parentElement).toHaveTextContent(
      "To add one, run omni setup on the host that should run it.",
    );
  });

  it.each([
    ["grok", true],
    ["acp:my-agent", true],
    ["acp:copilot-cli", false],
  ])("says what policies check on the %s card: %s", (harness, noted) => {
    hosts = [host({ configured_harnesses: { [harness]: true } })];
    renderAt("/settings/harnesses");

    const note = within(screen.getByTestId(`harness-card-${harness}`)).queryByText(
      "A coding agent over ACP. Policies check only what it asks you to approve.",
    );
    expect(note !== null).toBe(noted);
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
    const grok = within(screen.getByTestId("harness-card-grok"));
    expect(grok.getByText("Needs reconfiguration")).toBeTruthy();
  });
  it("lists Copilot over ACP as not reported on an older host, with no version footer", () => {
    hosts = [host({ configured_harnesses: { "claude-native": true } })];
    versions = {
      "acp:copilot-cli": versionView("acp:copilot-cli", "Copilot CLI"),
      claude: versionView("claude", "Claude"),
    };
    renderAt("/settings/harnesses");

    const cliCard = screen.getByTestId("harness-card-acp:copilot-cli");
    expect(within(cliCard).getByText("Copilot ACP")).toBeTruthy();
    expect(within(cliCard).getByText("Not reported by this host")).toBeTruthy();
    // A footer sits beside a card's link. Native Copilot runs the same CLI and shows its version.
    const footers = (harness: string) =>
      within(
        screen.getByTestId(`harness-card-${harness}`).parentElement as HTMLElement,
      ).queryAllByText("Installed 1.0.0");
    expect(footers("claude-native")).toHaveLength(1);
    expect(footers("copilot-native")).toHaveLength(1);
    expect(footers("acp:copilot-cli")).toHaveLength(0);
    expect(screen.getAllByText("Installed 1.0.0")).toHaveLength(2);
  });

  it.each([
    [null, 0],
    ["4.5.6", 1],
  ])("shows a custom agent as configured only, at version %s", (installed, footers) => {
    hosts = [host({ configured_harnesses: { "acp:my-agent": true } })];
    versions = {
      "acp:my-agent": versionView("acp:my-agent", "My agent", {
        installed_version: installed,
        status: installed ? "ok" : "unknown",
      }),
    };
    renderAt("/settings/harnesses");

    const card = screen.getByTestId("harness-card-acp:my-agent");
    expect(within(card).getByText("Configured").parentElement?.textContent).toBe("Configured");
    // A footer sits beside a card's link, so the card's cell is searched.
    const cell = within(card.parentElement as HTMLElement);
    expect(cell.queryAllByText(/^Installed/)).toHaveLength(footers);
  });

  it("says on the card why an ACP agent's command is refused", () => {
    hosts = [host({ configured_harnesses: { "acp:my-agent": false } })];
    versions = {
      "acp:my-agent": versionView("acp:my-agent", "My agent", {
        installed_version: null,
        status: "missing",
        cannot_start: "its program is a relative path",
      }),
    };
    renderAt("/settings/harnesses");

    const agent = within(screen.getByTestId("harness-card-acp:my-agent"));
    expect(agent.getByText("Can’t start: its program is a relative path")).toBeTruthy();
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

/** What the host says; the sentences themselves are pinned in test_fork_harness_state.py. */
const TOO_OLD =
  "GitHub Copilot 1.0.90 is too old; 1.0.119 or newer is needed. Run `copilot update`.";
const shownAs = (sentence: string) => sentence.replaceAll("`", "");

// The Claude SDK and the Codex SDK have no card of their own.
describe.each([
  ["claude-native", "Claude Code"],
  ["codex-native", "Codex"],
  ["copilot-native", "GitHub Copilot"],
  ["acp:copilot-cli", "Copilot ACP"],
])("the card and the page of %s", (harness, name) => {
  const cell = () =>
    within(screen.getByTestId(`harness-card-${harness}`).parentElement as HTMLElement);

  it.each([
    ["binary-missing", "missing", /^Not installed$/],
    ["version-too-low", "too-old", /^Needs reconfiguration$/],
    ["cli-unresponsive", "unknown", null],
  ] as const)("say the host's sentence for %s", (state, status, word) => {
    const id = reportIdForHarness(harness);
    hosts = [host({ configured_harnesses: { "acp:copilot-cli": true, [harness]: state } })];
    versions = {
      [id]: versionView(id, name, {
        installed_version: status === "too-old" ? "1.0.90" : null,
        status,
        cannot_start: TOO_OLD,
      }),
    };
    renderAt("/settings/harnesses");

    const line = cell().getByText(/is too old/);
    expect(line.textContent).toBe(`Can’t start: ${shownAs(TOO_OLD)}`);
    if (word) expect(cell().getByText(word)).toBeTruthy();
    expect(cell().queryByText("Configured")).toBeNull();
    cleanup();

    renderAt(`/settings/harnesses/${harness}`);
    openSettingsTab();
    expect(document.body).toHaveTextContent(`On my-laptop: ${shownAs(TOO_OLD)}`);
    expect(screen.queryByText("Configured")).toBeNull();
    const label = {
      missing: "Not installed",
      "too-old": "Needs reconfiguration",
      unknown: "Not checked",
    }[status];
    expect(screen.getAllByText(label, { exact: false }).length).toBeGreaterThan(0);
    const card = screen.getByRole("heading", { name: "Credential" }).parentElement;
    expect(card).toHaveTextContent(new RegExp(`${label}$`));
  });

  it("say it, without a button, on a server that doesn't install or update", () => {
    repair = false;
    const id = reportIdForHarness(harness);
    hosts = [host({ configured_harnesses: { [harness]: "version-too-low" } })];
    versions = { [id]: versionView(id, name, { cannot_start: TOO_OLD, can_update: true }) };
    renderAt("/settings/harnesses");

    expect(cell().getByText(/is too old/)).toHaveTextContent(shownAs(TOO_OLD));
    expect(cell().getByText("Outdated")).toBeTruthy();
    expect(cell().queryByRole("button", { name: /Update|Set up/ })).toBeNull();
    cleanup();

    renderAt(`/settings/harnesses/${harness}`);
    openSettingsTab();
    expect(document.body).toHaveTextContent(shownAs(TOO_OLD));
  });

  it.each([
    [true, "Needs reconfiguration"],
    [false, "Needs auth"],
  ])("say in the same words that it needs a sign-in, with set-up %s", (enabled, words) => {
    repair = enabled;
    hosts = [host({ configured_harnesses: { [harness]: "needs-auth" } })];
    renderAt("/settings/harnesses");

    expect(cell().getByText(words)).toBeTruthy();
    cleanup();
    if (!enabled) return;

    renderAt(`/settings/harnesses/${harness}`);
    openSettingsTab();
    expect(screen.getByText("Not signed in")).toBeTruthy();
    expect(screen.getByText(/^No .* on my-laptop, so new sessions can’t use/)).toBeTruthy();
    expect(screen.getAllByRole("button", { name: /^Reconfigure/ }).length).toBeGreaterThan(0);
  });

  it("keep the usual words for a host that sends no sentence", () => {
    hosts = [
      host({ configured_harnesses: { "acp:copilot-cli": true, [harness]: "version-too-low" } }),
    ];
    renderAt("/settings/harnesses");

    expect(cell().getByText("Needs reconfiguration")).toBeTruthy();
    expect(cell().queryByText(/Can’t start/)).toBeNull();
  });
});

describe("the button that updates a harness", () => {
  it.each(["claude-native", "codex-native", "copilot-native"])(
    "is on the page of %s",
    (harness) => {
      hosts = [
        host({ configured_harnesses: { "acp:copilot-cli": true, [harness]: "version-too-low" } }),
      ];
      renderAt(`/settings/harnesses/${harness}`);
      openSettingsTab();

      // The server of this test lists no installer, which makes it the plain label.
      expect(screen.getByRole("button", { name: "Set up" })).toBeTruthy();
    },
  );
});

it("shows no version on the terminal's card when an older host sends Copilot ACP's", () => {
  hosts = [
    host({
      configured_harnesses: { "copilot-native": "version-too-low", "acp:copilot-cli": true },
    }),
  ];
  versions = {
    "acp:copilot-cli": versionView("acp:copilot-cli", "GitHub Copilot", {
      installed_version: "1.0.129",
    }),
  };
  renderAt("/settings/harnesses");

  const card = (harness: string) =>
    within(screen.getByTestId(`harness-card-${harness}`).parentElement as HTMLElement);
  expect(card("copilot-native").getByText("Needs reconfiguration")).toBeTruthy();
  expect(card("copilot-native").queryByText(/1\.0\.129/)).toBeNull();
  expect(card("acp:copilot-cli").getByText("Installed 1.0.129")).toBeTruthy();
});

it("says which harnesses the host's system can't run, without a button that must fail", () => {
  const listed = { "claude-native": true, cursor: true, "cursor-native": false };
  hosts = [host({ configured_harnesses: { ...listed, "unavailable:cursor-native": true } })];
  versions = { "cursor-native": versionView("cursor", "Cursor", { can_update: true }) };
  renderAt("/settings/harnesses");

  const reason = "The Cursor terminal is not available on Windows yet. Choose another agent.";
  const card = screen.getByTestId("harness-card-cursor-native");
  expect(within(card).getByText("Not supported on Windows")).toBeTruthy();
  expect(card).toHaveTextContent(`Can’t start: ${reason}`);
  expect(within(card).queryByRole("button")).toBeNull();
  expect(card.closest("a")).toBeNull();
  cleanup();

  renderAt("/settings/harnesses/cursor-native");
  expect(screen.getByText("Not supported on Windows")).toBeTruthy();
  expect(screen.getByText(new RegExp(reason))).toBeTruthy();
  expect(screen.queryByRole("button", { name: /set up|install|update/i })).toBeNull();
});
