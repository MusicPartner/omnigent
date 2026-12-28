// Settings → Harnesses for the two Copilot harnesses: their MCP servers, Skills and Plugins tabs
// come from the host inventory, read-only. The host, its inventory and the composer are stubbed.

import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { TooltipProvider } from "@/components/ui/tooltip";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { HarnessInventory } from "@/hooks/useHarnessInventory";
import type { HarnessStartup, Host } from "@/hooks/useHosts";
import { SettingsHarnessesSection } from "./SettingsHarnessesSection";

const mcpToolsProbe = vi.hoisted(() => vi.fn());
vi.mock("@/hooks/useMcpServerTools", () => ({
  useMcpServerTools: (...args: unknown[]) => {
    mcpToolsProbe(...args);
    return { isPending: true };
  },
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
  arg_count: 1,
  environment: { inherit: true, variables: {}, unset: [] },
  // The relay name the host offers in session/new, as the host reports it.
  session_mcp_servers: ["omnigent"],
};

let hosts: Host[] = [];
let startupFailed = false;
vi.mock("@/hooks/useHosts", async (importActual) => ({
  ...(await importActual()),
  useHosts: () =>
    useQuery({
      queryKey: ["hosts", "copilot-pages"],
      queryFn: () => Promise.resolve(hosts),
      initialData: hosts,
    }),
  useHarnessStartup: () =>
    startupFailed
      ? { data: undefined, error: new Error("unreachable"), isPending: false }
      : { data: STARTUP, error: null, isPending: false },
  useRefreshHarnessAccounts: () => ({ data: undefined, isPending: false }),
}));

// Copilot's rows: an MCP server, a skill and a plugin that bundles one more server.
const COPILOT_INVENTORY: HarnessInventory = {
  status: "ready",
  unavailable: [],
  mcpUnsupported: false,
  isEmpty: false,
  context: {
    credentials: [],
    mcps: [{ id: "copilot:docs", name: "docs", harness: "copilot", detail: "docs.example.test" }],
    skills: [{ id: "copilot:triage", name: "triage", harness: "copilot", description: "Sort" }],
    plugins: [
      {
        id: "copilot-plugin",
        name: "review-kit",
        harness: "copilot",
        skills: [],
        skill_entries: [],
        mcp_entries: [{ id: "lint-id", name: "lint" }],
        marketplace: "github",
        version: "2.0",
        enabled: true,
      },
    ],
  },
};
const EMPTY_INVENTORY: HarnessInventory = {
  status: "ready",
  unavailable: [],
  mcpUnsupported: false,
  isEmpty: true,
  context: { credentials: [], mcps: [], skills: [], plugins: [] },
};
let inventory: HarnessInventory = COPILOT_INVENTORY;
vi.mock("@/hooks/useHarnessInventory", async (importActual) => ({
  ...(await importActual()),
  useHarnessInventory: () => inventory,
}));

afterEach(() => {
  cleanup();
  hosts = [];
  inventory = COPILOT_INVENTORY;
  startupFailed = false;
  mcpToolsProbe.mockReset();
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

// Radix Tabs activate on focus; jsdom's synthetic click doesn't move focus.
function selectTab(name: string) {
  const tab = screen.getByRole("tab", { name });
  fireEvent.focus(tab);
  fireEvent.click(tab);
}

const SDK_ONLY: Host = {
  host_id: "h1",
  name: "my-laptop",
  owner: "me",
  status: "online",
  configured_harnesses: { copilot: true },
};

const CLI_ONLY: Host = {
  host_id: "h1",
  name: "my-laptop",
  owner: "me",
  status: "online",
  configured_harnesses: { "acp:copilot-cli": true },
};

it("shows three Copilots, and a fourth only for an entry with other arguments", () => {
  const configured = { "copilot-native": true, copilot: true, "acp:copilot-cli": true };
  hosts = [{ ...CLI_ONLY, configured_harnesses: configured }];
  renderAt("/settings/harnesses");
  const cards = () =>
    screen.getAllByTestId(/^harness-card-.*copilot/).map((card) => card.dataset.testid);
  const three = [
    "harness-card-copilot-native",
    "harness-card-copilot",
    "harness-card-acp:copilot-cli",
  ];
  expect(cards()).toEqual(three);
  const search = (value: string) =>
    fireEvent.change(screen.getByTestId("harness-search"), { target: { value } });
  search("Copilot CLI");
  expect(cards()).toEqual(three);
  search("SDK");
  expect(cards()).toEqual(["harness-card-copilot"]);

  cleanup();
  hosts = [
    { ...CLI_ONLY, configured_harnesses: { ...configured, "acp:copilot-cli--review": true } },
  ];
  renderAt("/settings/harnesses");
  expect(cards()).toEqual([...three, "harness-card-acp:copilot-cli--review"]);
});

it("says what policies check for a Copilot entry with other arguments", () => {
  const configured = { "acp:copilot-cli": true, "acp:copilot-cli--review": true };
  hosts = [{ ...CLI_ONLY, configured_harnesses: configured }];
  renderAt("/settings/harnesses");
  const card = (harness: string) => screen.getByTestId(`harness-card-${harness}`);
  const checks = "A coding agent over ACP. Policies check only what it asks you to approve.";

  expect(card("acp:copilot-cli--review")).toHaveTextContent(checks);
  expect(card("acp:copilot-cli")).not.toHaveTextContent(checks);
});

it.each([
  ["Work Copilot", "Work Copilot"],
  ["Copilot-ACP", "Copilot ACP"],
])("names the card of a Copilot entry the server calls %s %s", async (label, name) => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => Response.json({ data: [{ id: "acp:copilot-cli", label }] })),
  );
  hosts = [CLI_ONLY];
  renderAt("/settings/harnesses");

  await vi.waitFor(() =>
    expect(screen.getByTestId("harness-card-acp:copilot-cli")).toHaveTextContent(name),
  );
  vi.unstubAllGlobals();
});

it("claims nothing about Copilot plugins when no row names one", () => {
  hosts = [SDK_ONLY];
  inventory = { ...COPILOT_INVENTORY, context: { ...COPILOT_INVENTORY.context, plugins: [] } };
  renderAt("/settings/harnesses/copilot");

  expect(screen.getByRole("tab", { name: "Skills · 1" })).toBeTruthy();
  expect(screen.queryByRole("tab", { name: /Plugins/ })).toBeNull();
  expect(screen.queryByText(/No plugins found/)).toBeNull();
});

describe("Copilot SDK page", () => {
  it("lists its MCP servers, skills and plugins, read-only, from the Copilot configuration", () => {
    hosts = [SDK_ONLY];
    renderAt("/settings/harnesses/copilot");

    expect(screen.getByRole("tab", { name: "MCP servers · 1" })).toBeTruthy();
    expect(screen.getByRole("tablist").getAttribute("aria-label")).toBe(
      "GitHub Copilot (SDK) MCP servers, skills and plugins",
    );
    // The mark on the icon shows the kind, so only a screen reader gets it beside the name.
    const heading = screen.getByRole("heading", { name: "GitHub Copilot (SDK)" });
    expect(heading.querySelector(".sr-only")).toHaveTextContent("(SDK)");
    expect(screen.getByRole("tab", { name: "Skills · 1" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Plugins · 1" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "From your Copilot configuration" })).toBeTruthy();
    expect(screen.getByTestId("catalog-row-docs")).toBeTruthy();
    // Copilot rows have no switch and no tool probe.
    expect(screen.queryByRole("switch")).toBeNull();
    expect(mcpToolsProbe).not.toHaveBeenCalled();
  });

  it("opens no skill content page, since Copilot's skill contents aren't served", () => {
    hosts = [SDK_ONLY];
    renderAt("/settings/harnesses/copilot");

    selectTab("Skills · 1");
    const row = screen.getByTestId("catalog-row-triage");
    expect(row.tagName).toBe("DIV");
    fireEvent.click(row);
    expect(screen.queryByText("Loading skill contents…")).toBeNull();
    expect(screen.queryByRole("heading", { name: "triage" })).toBeNull();
  });

  it("opens a plugin to its own MCP servers, read-only", () => {
    hosts = [SDK_ONLY];
    renderAt("/settings/harnesses/copilot");

    selectTab("Plugins · 1");
    fireEvent.click(screen.getByTestId("catalog-row-review-kit"));
    selectTab("MCPs · 1");
    expect(screen.getByRole("heading", { name: "review-kit" })).toBeTruthy();
    expect(screen.getByTestId("catalog-row-lint")).toBeTruthy();
    expect(screen.queryByRole("switch")).toBeNull();
  });

  it("shows the empty state, without an error, for a host that reports no Copilot rows", () => {
    hosts = [SDK_ONLY];
    inventory = EMPTY_INVENTORY;
    renderAt("/settings/harnesses/copilot");

    expect(screen.getByText("No MCP servers found on my-laptop.")).toBeTruthy();
    expect(screen.queryByText(/Couldn't load/)).toBeNull();
  });
});

it.each([
  ["acp:copilot-cli", CLI_ONLY, "1 configured argument (values not shown)"],
  ["copilot", SDK_ONLY, "1 configured argument. Update my-laptop to view values."],
] as const)("scopes withheld argument copy to ACP (%s)", (harness, host, message) => {
  hosts = [host];
  renderAt(`/settings/harnesses/${harness}`);
  selectTab("Settings");
  expect(screen.getByText(message)).toBeTruthy();
});

describe("Copilot CLI page", () => {
  it("lists the MCP servers Omnigent passes, then Copilot's own, under their own labels", () => {
    hosts = [CLI_ONLY];
    renderAt("/settings/harnesses/acp:copilot-cli");

    const passed = screen
      .getByRole("heading", { name: "MCP servers from Omnigent" })
      .closest("section");
    expect(passed).not.toBeNull();
    expect(within(passed!).getByText("omnigent")).toBeTruthy();
    expect(screen.queryByText(/Update .* to see its MCP servers/)).toBeNull();
    expect(screen.getByRole("heading", { name: "From your Copilot configuration" })).toBeTruthy();
    expect(screen.getByTestId("catalog-row-docs")).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Skills · 1" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Plugins · 1" })).toBeTruthy();
  });

  it("says once that neither list of MCP servers could be loaded", () => {
    hosts = [CLI_ONLY];
    startupFailed = true;
    inventory = { ...COPILOT_INVENTORY, unavailable: ["mcps"] };
    renderAt("/settings/harnesses/acp:copilot-cli");

    expect(screen.getAllByText("Couldn't load MCP servers from my-laptop.")).toHaveLength(1);
  });
});
