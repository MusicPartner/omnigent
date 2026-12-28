// The Settings page audit's checks for the fork's own settings, whose server features that audit
// leaves off: every control has its catalog owner, and every row and part renders somewhere.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { ManagedConnectionsSettings } from "@/components/connections/ManagedConnectionsSettings";
import { ForkCentralSettings } from "@/components/ForkCentralSettings";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { HarnessVersions } from "@/hooks/useHarnessReport";
import type { ManagedConnection } from "@/lib/connectionsApi";
import type { CentralSetting } from "@/lib/forkCentralSettings";
import type { HarnessReportRow, HarnessVersionView } from "@/lib/harnessReport";
import {
  accessibleName,
  auditSettingsDomFindings,
  renderedSettingsParts,
  type SettingsDomFinding,
  settingsCoverageProblems,
} from "@/test/settingsDomAudit";
import { AcpAgentsSection } from "../ForkAcpAgentForm";
import { ForkHarnessReadyStatus } from "../ForkHarnessReadyStatus";
import {
  HarnessVersionCheck,
  HarnessVersionFooter,
  HarnessVersionWarning,
} from "../HarnessVersionInfo";
import {
  CENTRAL_SETTING_ENTRIES,
  COPILOT_ACCOUNTS_ENTRIES,
  FORK_SETTINGS,
  HARNESS_VERSION_ENTRIES,
} from "./catalog/forkSettings";

const server = vi.hoisted(() => ({
  settings: [] as unknown[],
  connections: [] as unknown[],
  fails: false,
}));
vi.mock("@/hooks/forkCentralSettings", () => ({
  useCentralSettings: () => ({
    data: server.fails ? undefined : server.settings,
    error: server.fails ? new Error("unavailable") : null,
    isLoading: false,
    isFetching: false,
    refetch: vi.fn(),
  }),
  useSaveCentralSetting: () => ({ mutate: vi.fn(), isPending: false, error: null }),
  useCentralSettingHosts: () => ({
    data: {
      total: 120,
      offset: 0,
      limit: 50,
      hosts: [{ host_id: "h1", name: "Build host", status: "applies", reason: null }],
    },
    error: null,
    isLoading: false,
    isPlaceholderData: false,
  }),
}));
vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => ({
    features: { project_connections: true, harness_install: true },
    single_user: false,
  }),
}));
vi.mock("@/hooks/useIsAdmin", () => ({ useIsAdmin: () => true }));
vi.mock("@/hooks/useHosts", () => ({ useHosts: () => ({ data: [] }) }));
vi.mock("@/lib/connectionsApi", async (importActual) => ({
  ...(await importActual<Record<string, unknown>>()),
  listManagedConnections: () =>
    server.fails ? Promise.reject(new Error("unavailable")) : Promise.resolve(server.connections),
}));

const ENTRIES = new Map(FORK_SETTINGS.map((entry) => [entry.id, entry]));
const problems: string[] = [];
const rows = new Set<string>();
const parts = new Set<string>();

/** The hidden input a Radix checkbox or switch keeps its value in inside a form; no one uses it. */
const FORM_VALUE_INPUT = "input[aria-hidden='true'][tabindex='-1']";

/** Whether an unowned control is a checkbox item of its menu's declared choices. */
function isDeclaredMenuChoice(control: Element): boolean {
  if (!control.matches("[role=menuitemcheckbox]")) return false;
  const owner = control
    .closest("[data-settings-overlay-owner]")
    ?.getAttribute("data-settings-overlay-owner");
  const [id = "", part = ""] = owner?.split(":") ?? [];
  return ENTRIES.get(id)?.partChoices?.[part]?.includes(accessibleName(control)) === true;
}

/** The shared audit knows neither of these two kinds of control. */
function counts({ kind, element }: SettingsDomFinding): boolean {
  if (kind !== "unowned" || !element) return true;
  return !element.matches(FORM_VALUE_INPUT) && !isDeclaredMenuChoice(element);
}

/** Audits the whole document as it is now, and notes which rows and parts it shows. */
function audit(scenario: string) {
  const roots = [document.body];
  problems.push(
    ...auditSettingsDomFindings({ roots, entries: ENTRIES })
      .filter(counts)
      .map(({ message }) => `${scenario}: ${message}`),
  );
  for (const row of document.querySelectorAll("[data-settings-item]")) {
    rows.add(row.getAttribute("data-settings-item") ?? "");
  }
  for (const part of renderedSettingsParts(roots, ENTRIES)) parts.add(part);
}

function show(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <TooltipProvider>{ui}</TooltipProvider>
    </QueryClientProvider>,
    { wrapper: MemoryRouter },
  );
}

/** Audits with the menu or list that `opener` opens, then closes it. */
async function auditOpened(scenario: string, opener: HTMLElement, role: "listbox" | "menu") {
  fireEvent.keyDown(opener, { key: "ArrowDown" });
  const popup = await screen.findByRole(role);
  audit(scenario);
  fireEvent.keyDown(popup, { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole(role)).toBeNull());
}

beforeEach(() => {
  problems.length = 0;
  rows.clear();
  parts.clear();
});
afterEach(cleanup);

function auditHarnessVersions() {
  const version = (row: Partial<HarnessReportRow>, view: Partial<HarnessVersionView> = {}) =>
    ({
      row: {
        harness: "codex",
        display: "Codex",
        installed_version: "2.1.0",
        minimum_version: "2.1.0",
        latest_version: null,
        latest_source: "npm",
        latest_error: null,
        latest_checked_at: null,
        status: "ok",
        can_update: true,
        ...row,
      },
      updating: false,
      busy: null,
      failure: null,
      onUpdate: vi.fn(),
      onUpdateAnyway: vi.fn(),
      ...view,
    }) as HarnessVersionView;
  const newer = { latest_version: "2.2.0", status: "update-available" as const };
  const views = {
    newer: version(newer),
    "below the minimum": version({ installed_version: "2.0.0", status: "too-old" }),
    updating: version(newer, { updating: true }),
    busy: version(newer, { busy: { runningSessions: 2 } }),
  };
  for (const [state, view] of Object.entries(views)) {
    show(
      HARNESS_VERSION_ENTRIES.entries.map((entry) => (
        <HarnessVersionFooter key={entry.id} entry={entry} version={view} />
      )),
    );
    audit(`harness versions, ${state}`);
    cleanup();
  }
  for (const checking of [false, true]) {
    show(
      <HarnessVersionCheck
        versions={
          {
            enabled: true,
            hidden: false,
            checking,
            checkedAt: null,
            checkWarning: null,
            checkForUpdates: vi.fn(),
            forHarness: () => null,
          } satisfies HarnessVersions
        }
      />,
    );
    audit(`version check, ${checking ? "running" : "idle"}`);
    cleanup();
  }
  show(
    <HarnessVersionWarning
      versions={
        {
          enabled: true,
          hidden: false,
          checking: false,
          checkedAt: null,
          checkWarning: "Couldn't load harness versions.",
          retry: vi.fn(),
          checkForUpdates: vi.fn(),
          forHarness: () => null,
        } satisfies HarnessVersions
      }
    />,
  );
  audit("version check, failed to load");
  cleanup();
}

/** Each Copilot harness's account line on a machine with two and with three accounts. */
function auditCopilotAccounts() {
  const signIn = (login: string) => ({
    id: `github:credential-store:${login}`,
    label: `GitHub account ${login}`,
    auth_type: "credential store",
  });
  for (const logins of [
    ["first", "second"],
    ["first", "second", "third"],
  ]) {
    show(
      COPILOT_ACCOUNTS_ENTRIES.entries.map((entry) => (
        <ForkHarnessReadyStatus
          key={entry.id}
          signIn={null}
          credential="GitHub account first"
          providers={logins.map(signIn)}
          accountsEntry={entry}
        />
      )),
    );
    audit(`copilot accounts, ${logins.length}`);
    cleanup();
  }
}

/** The central settings as the server sends them, each with a value of its type and many hosts. */
function centralSettings(): CentralSetting[] {
  const typed: Partial<Record<string, object>> = {
    azure_devops_server: { value_type: "string_list", value: ["devops.example.com"] },
    claude_auto_compact_window: {
      value_type: "number",
      value: 200_000,
      minimum: 100_000,
      maximum: null,
      unit: "tokens",
    },
    claude_client_label: { value_type: "text", value: "cli", max_length: 40 },
  };
  return CENTRAL_SETTING_ENTRIES.members.map((name) => ({
    name,
    title: CENTRAL_SETTING_ENTRIES.entry(name).label,
    description: CENTRAL_SETTING_ENTRIES.entry(name).description,
    value_type: "bool",
    value: true,
    allowed_values: null,
    modes: ["host_decides", "enforced"],
    mode: "enforced",
    pinned: false,
    pinned_source: null,
    pinned_key: null,
    applies: "now",
    stricter_locally: false,
    host_summary: { total: 120, applies: 120, unsupported: 0, exceptions: [], exceptions_total: 0 },
    ...typed[name],
  })) as CentralSetting[];
}

function auditCentralSettings() {
  for (const setting of centralSettings()) {
    server.settings = [setting];
    show(<ForkCentralSettings />);
    audit(setting.name);
    fireEvent.click(screen.getByRole("button", { name: "Show hosts (120)" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    audit(`${setting.name} hosts`);
    cleanup();
  }
  // One more setting, chosen from a list, that this build's catalog doesn't know.
  server.settings = [
    {
      ...centralSettings()[0],
      name: "newer_setting",
      title: "Newer setting",
      value_type: "text",
      value: "low",
      allowed_values: ["low", "high"],
      max_length: 40,
    },
  ];
  show(<ForkCentralSettings />);
  expect(screen.getByRole("combobox", { name: "Newer setting" })).toBeInTheDocument();
  cleanup();
}

async function auditModelConnections() {
  const connection: ManagedConnection = {
    id: "c1",
    name: "Team gateway",
    scope: "personal",
    gateway_url: "https://gateway.example.com",
    backend: "archestra",
    route: "",
    models: [{ id: "example-model", harnesses: ["claude", "codex"] }],
    harnesses: ["claude", "codex", "copilot"],
    passthrough_families: ["copilot"],
    api_key: "****abcd",
    passthrough_key: "****1111",
    budget_key: "****2222",
  };
  server.connections = [connection];
  show(<ManagedConnectionsSettings />);
  fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
  const dialog = await screen.findByRole("dialog");
  audit("connections list, deleting one");
  fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  audit("connections list");

  fireEvent.click(screen.getByRole("button", { name: "Edit" }));
  audit("editing a connection");
  await auditOpened("backend list", screen.getByRole("combobox", { name: "Backend" }), "listbox");
  await auditOpened(
    "model list",
    screen.getByRole("combobox", { name: "Model to test" }),
    "listbox",
  );
  await auditOpened("API list", screen.getByRole("combobox", { name: "API to test" }), "listbox");
  await auditOpened("harness menu", screen.getByRole("button", { name: "Harnesses" }), "menu");
  await auditOpened(
    "passthrough menu",
    screen.getByRole("button", { name: "Use a passthrough key for" }),
    "menu",
  );
  for (const button of screen.getAllByRole("button", { name: "Replace key" })) {
    fireEvent.click(button);
  }
  audit("replacing the stored keys");
  cleanup();

  show(<ManagedConnectionsSettings />);
  fireEvent.click(await screen.findByRole("button", { name: "New connection" }));
  audit("creating a connection");
}

/** The Harnesses page's ACP agents: the list, the form and the delete question. */
async function auditAcpAgents() {
  const agent = {
    id: "goose",
    name: "Goose",
    command: "goose acp",
    model: null,
    env_passthrough: [],
    editable: true,
  };
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ agents: [agent] }))));
  show(
    <AcpAgentsSection
      host={{ host_id: "h1", name: "Build host", owner: "example-user", status: "online" }}
      cards={[]}
    />,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Manage ACP agents" }));
  const dialog = within(await screen.findByRole("dialog"));
  const press = (name: string) => fireEvent.click(dialog.getByRole("button", { name }));
  audit("acp agents, listed");
  press("Add agent");
  audit("acp agents, adding");
  press("Cancel");
  press("Edit");
  audit("acp agents, changing");
  fireEvent.change(dialog.getByRole("textbox", { name: "Command" }), { target: { value: "x" } });
  fireEvent.keyDown(dialog.getByRole("textbox", { name: "Command" }), { key: "Escape" });
  audit("acp agents, closing a changed form");
  fireEvent.click(screen.getByRole("button", { name: "Keep editing" }));
  press("Cancel");
  fireEvent.click(screen.getByRole("button", { name: "Discard changes" }));
  press("Delete");
  audit("acp agents, deleting");
  vi.unstubAllGlobals();
}

/** A page whose list the server did not send, with the button that asks again. */
async function auditLoadFailure(page: string, ui: ReactNode) {
  server.fails = true;
  show(ui);
  await screen.findByRole("button", { name: "Try again" });
  audit(`${page}, not loaded`);
  cleanup();
  server.fails = false;
}

it("finds an owner for every control of the fork's settings, and shows every row and part", async () => {
  auditHarnessVersions();
  auditCopilotAccounts();
  auditCentralSettings();
  await auditModelConnections();
  cleanup();
  await auditAcpAgents();
  cleanup();
  await auditLoadFailure("central settings", <ForkCentralSettings />);
  await auditLoadFailure("connections", <ManagedConnectionsSettings />);
  expect([...problems, ...settingsCoverageProblems(FORK_SETTINGS, rows, parts)]).toEqual([]);
}, 60_000);
