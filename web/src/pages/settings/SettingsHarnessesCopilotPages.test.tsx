// Settings → Harnesses for the two Copilot harnesses: their MCP servers, Skills and Plugins tabs
// come from the host inventory. The host, its inventory and the composer are stubbed.

import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { useQuery } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { HarnessInventory } from "@/hooks/useHarnessInventory";
import type { HarnessStartup, Host } from "@/hooks/useHosts";
import { renderAt } from "@/test/forkHarnessPage";

const mcpToolsProbe = vi.hoisted(() => vi.fn());
vi.mock("@/hooks/useMcpServerTools", () => ({
  useMcpServerTools: (...args: unknown[]) => {
    mcpToolsProbe(...args);
    return { isPending: true };
  },
}));

const setEnabled = vi.hoisted(() => vi.fn(async () => ({})));
vi.mock("@/lib/mcpServerEnabledApi", () => ({ setMcpServerEnabled: setEnabled }));

const skillContent = vi.hoisted(() => vi.fn());
vi.mock("@/hooks/useSkillContent", () => ({
  useSkillContent: (...args: unknown[]) => {
    skillContent(...args);
    return {
      isPending: false,
      error: null,
      data: { description: "Sort", content: "Triage body.", truncated: false },
    };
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

// Radix Tabs activate on focus; jsdom's synthetic click doesn't move focus.
function selectTab(name: string) {
  const tab = screen.getByRole("tab", { name });
  fireEvent.focus(tab);
  fireEvent.click(tab);
}

const TERMINAL_ONLY: Host = {
  host_id: "h1",
  name: "my-laptop",
  owner: "me",
  status: "online",
  configured_harnesses: { "copilot-native": true },
};

const SDK_ONLY: Host = { ...TERMINAL_ONLY, configured_harnesses: { copilot: true } };

const CLI_ONLY: Host = {
  host_id: "h1",
  name: "my-laptop",
  owner: "me",
  status: "online",
  configured_harnesses: { "acp:copilot-cli": true },
};

it("keeps every harness card", () => {
  hosts = [CLI_ONLY];
  renderAt("/settings/harnesses");
  const shown = screen
    .getAllByTestId(/^harness-card-/)
    .map((element) => element.dataset.testid!.replace("harness-card-", ""));

  expect(
    shown,
    "A visible harness card changed. Removing one is the maintainer's decision.",
  ).toEqual([
    "claude-native",
    "codex-native",
    "opencode-native",
    "devin-native",
    "copilot-native",
    "cursor-native",
    "pi-native",
    "antigravity-native",
    "kiro-native",
    "goose-native",
    "qwen-native",
    "kimi-native",
    "hermes-native",
    "copilot",
    "acp:copilot-cli",
  ]);
  // The icon's mark shows the kind, so only a screen reader gets it beside the name.
  const sdk = screen.getByTestId("harness-card-copilot");
  expect(within(sdk).getByText("(SDK)")).toHaveClass("sr-only");
});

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

it.each([
  // The host listed none: the tab says so, as Claude Code's does.
  [{}, "Plugins · 0", "No plugins found on my-laptop."],
  [{ unavailable: ["plugins" as const] }, "Plugins · 0", "Couldn't load plugins from my-laptop."],
  [
    { unavailable: ["plugins" as const], pluginsNotInstalled: true },
    "Plugins · 0",
    "Plugins not available: it is not installed on my-laptop.",
  ],
  // A host from before the list, and no row names a plugin: no tab.
  [{ pluginsUnsupported: true }, null, null],
])("shows the Copilot Plugins tab without plugins: %j", (state, tab, message) => {
  hosts = [TERMINAL_ONLY];
  inventory = {
    ...COPILOT_INVENTORY,
    ...state,
    context: { ...COPILOT_INVENTORY.context, plugins: [] },
  };
  renderAt("/settings/harnesses/copilot-native");

  expect(screen.getByRole("tab", { name: "Skills · 1" })).toBeTruthy();
  if (tab === null) {
    expect(screen.queryByRole("tab", { name: /Plugins/ })).toBeNull();
    return;
  }
  selectTab(tab);
  expect(screen.getByText(message!)).toBeTruthy();
});

describe("GitHub Copilot page", () => {
  it("lists its MCP servers, skills and plugins from the Copilot configuration", () => {
    hosts = [TERMINAL_ONLY];
    renderAt("/settings/harnesses/copilot-native");

    expect(screen.getByRole("tab", { name: "MCP servers · 1" })).toBeTruthy();
    expect(screen.getByRole("tablist").getAttribute("aria-label")).toBe(
      "MCP servers, skills and plugins of GitHub Copilot",
    );
    expect(screen.getByRole("heading", { name: "GitHub Copilot" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Skills · 1" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Plugins · 1" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "From your Copilot configuration" })).toBeTruthy();
    expect(screen.getByTestId("catalog-row-docs")).toBeTruthy();
    // A host that reports no on/off state, as an older server does, gets no switch.
    expect(screen.queryByRole("switch")).toBeNull();
  });

  it.each([
    ["copilot-native", TERMINAL_ONLY],
    ["copilot", SDK_ONLY],
    ["acp:copilot-cli", CLI_ONLY],
  ] as const)("switches a server off and asks for its tools on %s", async (harness, host) => {
    hosts = [host];
    const [docs] = COPILOT_INVENTORY.context.mcps;
    inventory = {
      ...COPILOT_INVENTORY,
      context: { ...COPILOT_INVENTORY.context, mcps: [{ ...docs, enabled: true }] },
    };
    renderAt(`/settings/harnesses/${harness}`);

    fireEvent.click(screen.getByTestId("catalog-row-docs"));
    expect(mcpToolsProbe).toHaveBeenLastCalledWith("h1", "copilot", "docs", undefined, {
      enabled: true,
      sourceId: undefined,
    });
    fireEvent.click(screen.getByRole("switch"));
    await vi.waitFor(() =>
      expect(setEnabled).toHaveBeenCalledWith(
        "h1",
        expect.objectContaining({ harness: "copilot", server: "docs", enabled: false }),
      ),
    );
  });

  it.each([
    ["copilot-native", TERMINAL_ONLY],
    ["copilot", SDK_ONLY],
    ["acp:copilot-cli", CLI_ONLY],
  ] as const)("opens a skill's contents on %s", (harness, host) => {
    hosts = [host];
    renderAt(`/settings/harnesses/${harness}`);

    selectTab("Skills · 1");
    fireEvent.click(screen.getByTestId("catalog-row-triage"));

    expect(screen.getByRole("heading", { name: "triage" })).toBeTruthy();
    expect(screen.getByText("Triage body.")).toBeTruthy();
    expect(skillContent).toHaveBeenLastCalledWith("h1", harness, "triage", {
      enabled: true,
      sourceId: undefined,
    });
  });

  it("opens a plugin to its own MCP servers", () => {
    hosts = [TERMINAL_ONLY];
    renderAt("/settings/harnesses/copilot-native");

    selectTab("Plugins · 1");
    fireEvent.click(screen.getByTestId("catalog-row-review-kit"));
    selectTab("MCPs · 1");
    expect(screen.getByRole("heading", { name: "review-kit" })).toBeTruthy();
    expect(screen.getByTestId("catalog-row-lint")).toBeTruthy();
    expect(screen.queryByRole("switch")).toBeNull();
  });

  it("shows the empty state, without an error, for a host that reports no Copilot rows", () => {
    hosts = [TERMINAL_ONLY];
    inventory = EMPTY_INVENTORY;
    renderAt("/settings/harnesses/copilot-native");

    expect(screen.getByText("No MCP servers found on my-laptop.")).toBeTruthy();
    expect(screen.queryByText(/Couldn't load/)).toBeNull();
  });
});

it.each([
  ["acp:copilot-cli", CLI_ONLY, "1 configured argument (values not shown)"],
  ["copilot-native", TERMINAL_ONLY, "1 configured argument. Update my-laptop to view values."],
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
