import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { TooltipProvider } from "@/components/ui/tooltip";
import { getProject, updateProjectConfig } from "@/lib/projectsApi";
import { ProjectSettingsDialog } from "./ProjectSettingsDialog";

vi.mock("@/lib/projectsApi", () => ({
  getProject: vi.fn(),
  updateProjectConfig: vi.fn(),
  createProject: vi.fn(),
}));
vi.mock("@/hooks/useHosts", () => ({
  useHosts: () => ({ data: [] }),
  useHostModelOptions: () => ({ data: [] }),
}));
vi.mock("@/hooks/useAvailableAgents", () => ({
  useAvailableAgents: () => ({ data: [] }),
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

beforeEach(() => {
  order.length = 0;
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

  it("has one Save that writes the config, then the edited connection, then closes", async () => {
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
    const onOpenChange = renderDialog();
    await waitFor(() => expect(screen.getByTestId("project-settings-save")).not.toBeDisabled());
    expect(screen.queryByRole("button", { name: /^Save (Claude|Codex)$/ })).toBeNull();

    const claude = await screen.findByTestId("project-connection-claude");
    fireEvent.click(claude.querySelector("[role=combobox]") as HTMLElement);
    fireEvent.click(await screen.findByRole("option", { name: "Model connection" }));
    fireEvent.click(screen.getByRole("combobox", { name: "Claude model connection" }));
    fireEvent.click(await screen.findByRole("option", { name: /Team/ }));
    expect(api.setProjectConnection).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId("project-settings-save"));
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(order).toEqual(["config", "connection"]);
    expect(api.setProjectConnection).toHaveBeenCalledTimes(1);
  });

  it("disables Save while an edited connection is incomplete", async () => {
    renderDialog();
    await waitFor(() => expect(screen.getByTestId("project-settings-save")).not.toBeDisabled());
    const claude = await screen.findByTestId("project-connection-claude");
    fireEvent.click(claude.querySelector("[role=combobox]") as HTMLElement);
    fireEvent.click(await screen.findByRole("option", { name: "Model connection" }));
    expect(screen.getByTestId("project-settings-save")).toBeDisabled();
  });
});
