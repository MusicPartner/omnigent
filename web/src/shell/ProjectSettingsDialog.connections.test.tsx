import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { TooltipProvider } from "@/components/ui/tooltip";
import {
  readProjectLaunchDefaults,
  writeProjectLaunchDefaults,
} from "@/lib/projectLaunchPreferences";
import { getProject, updateProjectConfig } from "@/lib/projectsApi";
import { testAgent } from "@/test/agentFixtures";
import { toast } from "sonner";
import { ProjectSettingsDialog } from "./ProjectSettingsDialog";

vi.mock("@/lib/projectsApi", () => ({
  getProject: vi.fn(),
  updateProjectConfig: vi.fn(),
  createProject: vi.fn(),
}));
const catalog = vi.hoisted(() => ({
  agents: { data: [] as unknown[] },
  hosts: { data: [] as unknown[] },
  models: { data: [] as unknown[] },
}));
vi.mock("@/hooks/useHosts", () => ({
  useHosts: () => catalog.hosts,
  useHostModelOptions: () => catalog.models,
}));
vi.mock("@/hooks/useAvailableAgents", () => ({
  useAvailableAgents: () => catalog.agents,
  prefetchAvailableAgentDetails: vi.fn(),
}));
vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => ({
    managed_sandboxes_enabled: false,
    sandbox_provider: null,
    features: { project_connections: true },
  }),
}));
const api = vi.hoisted(() => ({
  listManagedConnections: vi.fn(),
  setProjectConnection: vi.fn(),
  clearProjectConnection: vi.fn(),
}));
vi.mock("@/lib/connectionsApi", async (importActual) => ({
  ...(await importActual<Record<string, unknown>>()),
  ...api,
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const order: string[] = [];

function renderDialog(onOpenChange = vi.fn()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <TooltipProvider>
        <ProjectSettingsDialog
          open
          onOpenChange={onOpenChange}
          projectId="p_1"
          projectName="Work"
        />
      </TooltipProvider>
    </QueryClientProvider>,
  );
  return onOpenChange;
}

const teamConnection = (id: string, name: string) => ({
  id,
  name,
  scope: "personal",
  harnesses: ["copilot"],
  passthrough_families: [],
  models: [],
  effective_models: { copilot: [{ id: `${id}-model`, display_name: `${name} Model` }] },
});

/** A project on a native Copilot agent, pinned to c1, on a host that lists `auto`. */
function pinCopilotProject() {
  catalog.agents.data = [
    testAgent("ag_copilot", "copilot-native-ui", {
      display_name: "GitHub Copilot",
      harness: "copilot-native",
    }),
  ];
  catalog.hosts.data = [{ host_id: "host_1", name: "laptop", status: "online" }];
  catalog.models.data = [{ id: "auto", displayName: "auto" }];
  const config = {
    agent_id: "ag_copilot",
    connections: { copilot: { source: "managed", connection_id: "c1", enforce: true } },
  };
  vi.mocked(getProject).mockResolvedValue({ id: "p_1", name: "Work", config });
  api.listManagedConnections.mockResolvedValue([
    teamConnection("c1", "Team"),
    teamConnection("c2", "Other"),
  ]);
}

async function expectModelOptions(listed: string, unlisted: string[]) {
  const trigger = await screen.findByTestId("project-settings-model");
  await waitFor(() => expect(trigger).not.toBeDisabled());
  fireEvent.click(trigger);
  await waitFor(() => {
    const options = screen.getAllByRole("option").map((option) => option.textContent);
    expect(options).toContain(listed);
    for (const label of unlisted) expect(options).not.toContain(label);
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
  order.length = 0;
  catalog.agents.data = [];
  catalog.hosts.data = [];
  catalog.models.data = [];
  vi.mocked(getProject).mockResolvedValue({ id: "p_1", name: "Work", config: {} });
  vi.mocked(updateProjectConfig).mockImplementation(async () => {
    order.push("config");
    return { id: "p_1", name: "Work", config: {} };
  });
  api.listManagedConnections.mockResolvedValue([]);
  api.setProjectConnection.mockImplementation(async () => {
    order.push("connection");
    return { id: "p_1", name: "Work", config: {} };
  });
});
afterEach(cleanup);

describe("ProjectSettingsDialog connections", () => {
  it("links to the bound connection instead of listing its models", async () => {
    const config = {
      base_branch: "main",
      connections: { copilot: { source: "managed", connection_id: "team" } },
    };
    vi.mocked(getProject).mockResolvedValue({ id: "p_1", name: "Work", config });
    api.listManagedConnections.mockResolvedValue([
      {
        id: "team",
        name: "Team",
        harnesses: ["copilot"],
        passthrough_families: [],
        models: [],
        effective_models: { copilot: [{ id: "small", display_name: "Quick" }] },
      },
    ]);
    renderDialog();
    expect(await screen.findByRole("link", { name: "View connection" })).toHaveAttribute(
      "href",
      "/settings/connections#connection-team",
    );
    expect(screen.queryByText(/Quick/)).toBeNull();
  });

  const claudeTeam = () => {
    api.listManagedConnections.mockResolvedValue([
      {
        id: "team",
        name: "Team",
        scope: "personal",
        harnesses: ["claude"],
        passthrough_families: [],
        models: [],
      },
    ]);
    const bound = {
      base_branch: "old",
      connections: { claude: { source: "managed", connection_id: "team" } },
    };
    vi.mocked(getProject).mockResolvedValue({
      id: "p_1",
      name: "Work",
      config: { base_branch: "old", use_worktree: true },
    });
    api.setProjectConnection.mockImplementation(async () => {
      order.push("connection");
      return { id: "p_1", name: "Work", config: { ...bound, use_worktree: true } };
    });
  };

  const pickClaudeConnection = async () => {
    const claude = await screen.findByTestId("project-connection-claude");
    fireEvent.click(claude.querySelector("[role=combobox]") as HTMLElement);
    fireEvent.click(await screen.findByRole("option", { name: "Model connection" }));
    fireEvent.click(screen.getByRole("combobox", { name: "Claude model connection" }));
    fireEvent.click(await screen.findByRole("option", { name: /Team/ }));
  };

  const saveConnections = () =>
    fireEvent.click(screen.getByRole("button", { name: "Save connections" }));
  const saveDialog = () => fireEvent.click(screen.getByTestId("project-settings-save"));
  const sentConfig = () => vi.mocked(updateProjectConfig).mock.calls[0][1];

  it("keeps a connection saved first out of the dialog's Save, and the edits in it", async () => {
    claudeTeam();
    const onOpenChange = renderDialog();
    const branch = await screen.findByDisplayValue("old");
    fireEvent.change(branch, { target: { value: "new" } });
    await pickClaudeConnection();
    saveConnections();
    await waitFor(() => expect(order).toEqual(["connection"]));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Save connections" })).toBeDisabled(),
    );
    expect(branch).toHaveValue("new");

    saveDialog();
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(sentConfig()).toMatchObject({ base_branch: "new" });
    expect(sentConfig()).not.toHaveProperty("connections");
  });

  it("holds the dialog's Save, with the reason, while a connection is unsaved", async () => {
    claudeTeam();
    renderDialog();
    await screen.findByDisplayValue("old");
    await pickClaudeConnection();
    expect(screen.getByText("Save connections first.")).toBeInTheDocument();
    expect(screen.getByTestId("project-settings-save")).toBeDisabled();

    saveConnections();
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Connections saved."));
    await waitFor(() => expect(screen.getByTestId("project-settings-save")).toBeEnabled());
    expect(screen.queryByText("Save connections first.")).toBeNull();
    expect(updateProjectConfig).not.toHaveBeenCalled();
  });

  it("names None as the way out when there is no connection to pick", async () => {
    renderDialog();
    fireEvent.click(await screen.findByLabelText("Claude connection source"));
    fireEvent.click(await screen.findByRole("option", { name: "Model connection" }));
    expect(screen.getByText("Choose a connection or None, then save.")).toBeInTheDocument();
    expect(screen.queryByText("Save connections first.")).toBeNull();
  });

  it("says that new sessions can't start when a required connection is gone", async () => {
    claudeTeam();
    const claude = { source: "managed", connection_id: "gone", enforce: true };
    const config = { base_branch: "old", connections: { claude } };
    vi.mocked(getProject).mockResolvedValue({ id: "p_1", name: "Work", config });
    renderDialog();
    expect(await screen.findByText(/New sessions can't start\./)).toHaveClass("text-amber-700");
  });

  it.each([
    [false, 0],
    [true, 1],
  ])("closes over an unsaved connection only when confirmed (%s)", async (answer, closed) => {
    claudeTeam();
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(answer);
    const onOpenChange = renderDialog();
    await pickClaudeConnection();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(onOpenChange).toHaveBeenCalledTimes(closed);
    expect(api.setProjectConnection).not.toHaveBeenCalled();
    confirm.mockRestore();
  });

  it("offers no connection save over a project that was not read", async () => {
    claudeTeam();
    vi.mocked(getProject).mockRejectedValue(new Error("503"));
    renderDialog();
    await screen.findByTestId("project-settings-load-error");
    await waitFor(() => expect(api.listManagedConnections).toHaveBeenCalled());
    await new Promise<void>((resolve) => {
      setTimeout(resolve, 0);
    });
    expect(screen.queryByTestId("project-connection-claude")).toBeNull();
    expect(screen.queryByRole("button", { name: "Save connections" })).toBeNull();
    expect(screen.queryByText("Loading connections…")).toBeNull();
  });

  const pickConnection = async (family: string, label: string) => {
    const block = await screen.findByTestId(`project-connection-${family}`);
    fireEvent.click(block.querySelector("[role=combobox]") as HTMLElement);
    fireEvent.click(await screen.findByRole("option", { name: "Model connection" }));
    fireEvent.click(screen.getByRole("combobox", { name: `${label} model connection` }));
    fireEvent.click(await screen.findByRole("option", { name: /Team/ }));
  };

  it("keeps the choice of the harness whose save failed", async () => {
    claudeTeam();
    api.listManagedConnections.mockResolvedValue([
      { ...teamConnection("team", "Team"), harnesses: ["claude", "codex"] },
    ]);
    api.setProjectConnection.mockImplementation(async (_project: string, family: string) => {
      if (family === "codex") throw new Error("nope");
      const claude = { source: "managed", connection_id: "team", enforce: true };
      return { id: "p_1", name: "Work", config: { connections: { claude } } };
    });
    renderDialog();
    await pickConnection("claude", "Claude");
    await pickConnection("codex", "Codex");
    saveConnections();
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("nope"));
    expect(screen.getByRole("combobox", { name: "Codex model connection" })).toHaveTextContent(
      "Team",
    );
    expect(screen.getByRole("button", { name: "Save connections" })).toBeEnabled();
  });

  it("holds the dialog's Save while connections save", async () => {
    claudeTeam();
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    let finish = () => {};
    api.setProjectConnection.mockImplementation(
      () =>
        new Promise((resolve) => {
          const claude = { source: "managed", connection_id: "team", enforce: true };
          finish = () => resolve({ id: "p_1", name: "Work", config: { connections: { claude } } });
        }),
    );
    renderDialog();
    await screen.findByDisplayValue("old");
    await pickClaudeConnection();
    const connections = screen.getByRole("button", { name: "Save connections" });
    fireEvent.click(connections);
    expect(screen.getByTestId("project-settings-save")).toBeDisabled();
    saveDialog();
    fireEvent.click(connections);
    await waitFor(() => expect(api.setProjectConnection).toHaveBeenCalledTimes(1));
    expect(updateProjectConfig).not.toHaveBeenCalled();
    expect(confirm).not.toHaveBeenCalled();
    finish();
    await waitFor(() => expect(screen.getByTestId("project-settings-save")).toBeEnabled());
    confirm.mockRestore();
  });

  it("holds the connections' Save while the dialog saves", async () => {
    claudeTeam();
    vi.mocked(updateProjectConfig).mockImplementation(() => new Promise(() => {}));
    renderDialog();
    await screen.findByDisplayValue("old");
    saveDialog();
    await waitFor(() => expect(updateProjectConfig).toHaveBeenCalled());
    await pickClaudeConnection();
    expect(screen.getByRole("button", { name: "Save connections" })).toBeDisabled();
  });

  it("asks about a connection picked while the dialog's Save runs", async () => {
    claudeTeam();
    let finish = () => {};
    vi.mocked(updateProjectConfig).mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = () => resolve({ id: "p_1", name: "Work", config: {} });
        }),
    );
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const onOpenChange = renderDialog();
    await screen.findByDisplayValue("old");
    saveDialog();
    await waitFor(() => expect(updateProjectConfig).toHaveBeenCalled());
    await pickClaudeConnection();
    finish();
    await waitFor(() => expect(confirm).toHaveBeenCalled());
    expect(onOpenChange).not.toHaveBeenCalled();
    confirm.mockRestore();
  });

  const lastStart = { hostId: "host_1", workspace: "/work/repo" };

  it.each([
    ["keeps", "old", lastStart],
    ["drops", "changed elsewhere", null],
  ])("%s the last start when a connection is saved (%s)", async (_verb, branch, kept) => {
    claudeTeam();
    writeProjectLaunchDefaults("p_1", lastStart, { base_branch: "old", use_worktree: true });
    const saved = {
      base_branch: branch,
      use_worktree: true,
      connections: { claude: { source: "managed", connection_id: "team", enforce: true } },
    };
    api.setProjectConnection.mockResolvedValue({ id: "p_1", name: "Work", config: saved });
    renderDialog();
    await pickClaudeConnection();
    saveConnections();
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Save connections" })).toBeDisabled(),
    );
    await waitFor(() => expect(api.setProjectConnection).toHaveBeenCalled());
    expect(readProjectLaunchDefaults("p_1", saved)).toEqual(kept);
  });

  it("counts None chosen again as nothing to save", async () => {
    claudeTeam();
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const onOpenChange = renderDialog();
    await pickClaudeConnection();
    const claude = screen.getByTestId("project-connection-claude");
    fireEvent.click(claude.querySelector("[role=combobox]") as HTMLElement);
    fireEvent.click(await screen.findByRole("option", { name: "None" }));
    expect(screen.getByRole("button", { name: "Save connections" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(confirm).not.toHaveBeenCalled();
    expect(onOpenChange).toHaveBeenCalledWith(false);
    confirm.mockRestore();
  });

  it("lists the pinned connection's models as default models, not the host's", async () => {
    pinCopilotProject();
    renderDialog();
    await expectModelOptions("Team Model", ["auto"]);
  });

  it("lists a newly picked connection's models once it is saved", async () => {
    pinCopilotProject();
    api.setProjectConnection.mockResolvedValue({
      id: "p_1",
      name: "Work",
      config: {
        agent_id: "ag_copilot",
        connections: { copilot: { source: "managed", connection_id: "c2", enforce: true } },
      },
    });
    renderDialog();
    const copilot = await screen.findByTestId("project-connection-copilot");
    fireEvent.click(
      await within(copilot).findByRole("combobox", { name: "Copilot model connection" }),
    );
    fireEvent.click(await screen.findByRole("option", { name: /Other/ }));
    fireEvent.click(screen.getByRole("button", { name: "Save connections" }));
    await waitFor(() => expect(api.setProjectConnection).toHaveBeenCalled());
    await expectModelOptions("Other Model", ["auto", "Team Model"]);
  });
});
