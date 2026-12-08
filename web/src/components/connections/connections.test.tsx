import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ManagedConnection } from "@/lib/connectionsApi";
import { ManagedConnectionsSettings } from "./ManagedConnectionsSettings";
import { ProjectConnectionsSection } from "./ProjectConnectionsSection";
import { useProjectConnectionDrafts } from "./useProjectConnectionDrafts";

const state = vi.hoisted(() => ({
  features: { project_connections: true } as Record<string, boolean>,
  isAdmin: false,
  singleUser: false,
}));
vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => ({ features: state.features, single_user: state.singleUser }),
}));
vi.mock("@/hooks/useIsAdmin", () => ({ useIsAdmin: () => state.isAdmin }));

const api = vi.hoisted(() => ({
  listManagedConnections: vi.fn(),
  createManagedConnection: vi.fn(),
  updateManagedConnection: vi.fn(),
  deleteManagedConnection: vi.fn(),
  setProjectConnection: vi.fn(),
  clearProjectConnection: vi.fn(),
}));
vi.mock("@/lib/connectionsApi", async (importActual) => ({
  ...(await importActual<Record<string, unknown>>()),
  ...api,
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const CONNECTION: ManagedConnection = {
  id: "c1",
  name: "Team gateway",
  scope: "personal",
  gateway_url: "https://gateway.example.com",
  backend: "generic",
  route: "",
  models: [],
  harnesses: ["claude", "codex"],
  api_key: "****abcd",
  budget_key: null,
};
const SHARED: ManagedConnection = { ...CONNECTION, id: "c2", name: "Org gateway", scope: "shared" };

function renderWithClient(ui: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

beforeEach(() => {
  state.features = { project_connections: true };
  state.isAdmin = false;
  state.singleUser = false;
  for (const fn of Object.values(api)) fn.mockReset();
  api.listManagedConnections.mockResolvedValue([CONNECTION]);
});
afterEach(cleanup);

describe("ManagedConnectionsSettings", () => {
  it("renders nothing and asks the server nothing while the flag is off", () => {
    state.features = {};
    const { container } = renderWithClient(<ManagedConnectionsSettings />);
    expect(container).toBeEmptyDOMElement();
    expect(api.listManagedConnections).not.toHaveBeenCalled();
  });

  it("explains that the operator must configure a cipher when the list route is absent", async () => {
    api.listManagedConnections.mockResolvedValue(null);
    renderWithClient(<ManagedConnectionsSettings />);
    expect(await screen.findByTestId("connections-unavailable")).toHaveTextContent(
      /credential cipher/,
    );
    expect(screen.queryByRole("button", { name: /new connection/i })).toBeNull();
  });

  it("shows an empty state, and the masked key of a listed connection", async () => {
    api.listManagedConnections.mockResolvedValueOnce([]);
    const empty = renderWithClient(<ManagedConnectionsSettings />);
    expect(await screen.findByTestId("connections-empty")).toBeInTheDocument();
    empty.unmount();

    renderWithClient(<ManagedConnectionsSettings />);
    expect(await screen.findByText("Team gateway")).toBeInTheDocument();
    expect(screen.getByText("****abcd")).toBeInTheDocument();
  });

  it("edits without echoing the key, and sends a key only after Replace key", async () => {
    api.updateManagedConnection.mockResolvedValue(CONNECTION);
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));

    // The stored key is a mask with a Replace action, never an input holding a key.
    expect(screen.getByTestId("mc-api-key-masked")).toHaveTextContent("****abcd");
    expect(document.querySelector("#mc-api-key")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.updateManagedConnection).toHaveBeenCalledTimes(1));
    expect(api.updateManagedConnection.mock.calls[0][1]).not.toHaveProperty("api_key");

    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    fireEvent.click(screen.getByRole("button", { name: "Replace key" }));
    const input = document.querySelector<HTMLInputElement>("#mc-api-key");
    expect(input).toHaveValue("");
    expect(input).toHaveAttribute("type", "password");
    fireEvent.change(input as HTMLInputElement, { target: { value: "sk-new-key" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.updateManagedConnection).toHaveBeenCalledTimes(2));
    expect(api.updateManagedConnection.mock.calls[1][1]).toMatchObject({ api_key: "sk-new-key" });
  });

  it("offers the shared switch to admins only", async () => {
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: /new connection/i }));
    expect(screen.queryByRole("switch", { name: "Shared with everyone" })).toBeNull();
    cleanup();

    state.isAdmin = true;
    api.createManagedConnection.mockResolvedValue(CONNECTION);
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: /new connection/i }));
    fireEvent.change(document.querySelector("#mc-name") as HTMLInputElement, {
      target: { value: "Org" },
    });
    fireEvent.change(document.querySelector("#mc-url") as HTMLInputElement, {
      target: { value: "https://gateway.example.com" },
    });
    fireEvent.change(document.querySelector("#mc-api-key") as HTMLInputElement, {
      target: { value: "sk-1" },
    });
    fireEvent.click(screen.getByRole("switch", { name: "Shared with everyone" }));
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(api.createManagedConnection).toHaveBeenCalledTimes(1));
    expect(api.createManagedConnection.mock.calls[0][0]).toMatchObject({
      shared: true,
      api_key: "sk-1",
    });
  });

  it("offers Copilot as a harness and says what a connection does for it", async () => {
    api.createManagedConnection.mockResolvedValue(CONNECTION);
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: /new connection/i }));
    expect(screen.queryByTestId("copilot-connection-note")).toBeNull();
    fireEvent.click(screen.getByRole("checkbox", { name: "Copilot" }));
    expect(screen.getByTestId("copilot-connection-note")).toHaveTextContent(
      /Copilot SDK and the Copilot CLI agent/,
    );
    fireEvent.change(document.querySelector("#mc-name") as HTMLInputElement, {
      target: { value: "Team" },
    });
    fireEvent.change(document.querySelector("#mc-url") as HTMLInputElement, {
      target: { value: "https://gateway.example.com" },
    });
    fireEvent.change(document.querySelector("#mc-api-key") as HTMLInputElement, {
      target: { value: "sk-1" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(api.createManagedConnection).toHaveBeenCalledTimes(1));
    expect(api.createManagedConnection.mock.calls[0][0].harnesses).toContain("copilot");
  });

  it("lets only an admin change a shared connection", async () => {
    api.listManagedConnections.mockResolvedValue([CONNECTION, SHARED]);
    renderWithClient(<ManagedConnectionsSettings />);
    await screen.findByText("Org gateway");
    expect(screen.getAllByRole("button", { name: "Edit" })).toHaveLength(1);
    cleanup();

    state.isAdmin = true;
    renderWithClient(<ManagedConnectionsSettings />);
    await screen.findByText("Org gateway");
    expect(screen.getAllByRole("button", { name: "Edit" })).toHaveLength(2);
  });

  it("confirms in a dialog that names the connection before deleting", async () => {
    api.deleteManagedConnection.mockResolvedValue(undefined);
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
    expect(api.deleteManagedConnection).not.toHaveBeenCalled();
    expect(await screen.findByRole("dialog")).toHaveTextContent("Delete Team gateway?");
    fireEvent.click(screen.getByRole("button", { name: "Delete connection" }));
    await waitFor(() => expect(api.deleteManagedConnection).toHaveBeenCalledWith("c1"));
  });

  it("does not delete when the dialog is cancelled", async () => {
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
    fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(api.deleteManagedConnection).not.toHaveBeenCalled();
  });

  it("titles the page and badges each connection's scope", async () => {
    api.listManagedConnections.mockResolvedValue([CONNECTION, SHARED]);
    renderWithClient(<ManagedConnectionsSettings />);
    expect(screen.getByRole("heading", { level: 1, name: "Connections" })).toBeInTheDocument();
    expect(
      screen.getByText(/Model gateway connections that projects can bind/),
    ).toBeInTheDocument();
    await screen.findByText("Org gateway");
    expect(screen.getByText("Personal")).toBeInTheDocument();
    expect(screen.getByText("Shared")).toBeInTheDocument();
  });

  it("marks the default model in the form's model list", async () => {
    api.listManagedConnections.mockResolvedValue([
      {
        ...CONNECTION,
        models: [{ id: "model-a" }, { id: "model-b", default: true }],
      },
    ]);
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const list = screen.getByTestId("mc-model-list");
    expect(list).toHaveTextContent("model-a");
    expect(list.querySelectorAll("[data-slot=badge]")).toHaveLength(1);
    expect(list.querySelector("[data-slot=badge]")?.closest("li")).toHaveTextContent("model-b");
  });
});

/** Stands in for the project settings dialog: the section plus its one Save. */
function SectionWithSave({ projectId, config }: { projectId: string | null; config: object }) {
  const connections = useProjectConnectionDrafts(projectId, config, true);
  return (
    <>
      <ProjectConnectionsSection projectId={projectId} config={config} state={connections} />
      <button type="button" disabled={connections.problem !== null} onClick={connections.saveAll}>
        Save
      </button>
    </>
  );
}

function chooseSource(family: "claude" | "codex", option: string) {
  const block = screen.getByTestId(`project-connection-${family}`);
  fireEvent.click(block.querySelector("[role=combobox]") as HTMLElement);
  return screen.findByRole("option", { name: option }).then((item) => fireEvent.click(item));
}

describe("ProjectConnectionsSection", () => {
  const config = {
    connections: { codex: { source: "harness-native", codex_profile: "team-a", enforce: true } },
  };

  it("renders nothing while the flag is off or without a stored project", () => {
    state.features = {};
    const off = renderWithClient(<SectionWithSave projectId="p1" config={config} />);
    expect(screen.queryByTestId("project-connections")).toBeNull();
    off.unmount();
    state.features = { project_connections: true };
    renderWithClient(<SectionWithSave projectId={null} config={{}} />);
    expect(screen.queryByTestId("project-connections")).toBeNull();
  });

  it("shows the current binding for each family and no per-harness Save", () => {
    renderWithClient(<SectionWithSave projectId="p1" config={config} />);
    expect(screen.getByTestId("project-connection-codex-current")).toHaveTextContent(
      "Harness configuration: team-a",
    );
    expect(screen.getByTestId("project-connection-claude-current")).toHaveTextContent(
      "No connection",
    );
    expect(screen.queryByRole("button", { name: /^Save (Claude|Codex)$/ })).toBeNull();
    expect(screen.getAllByRole("button", { name: "Save" })).toHaveLength(1);
  });

  it("saves nothing until Save, then writes only the families that changed", async () => {
    api.setProjectConnection.mockResolvedValue({ id: "p1", name: "P", config: {} });
    renderWithClient(<SectionWithSave projectId="p1" config={{}} />);
    await chooseSource("claude", "The harness's own configuration");
    fireEvent.change(screen.getByPlaceholderText("/path/to/settings.json"), {
      target: { value: "/etc/claude/settings.json" },
    });
    expect(api.setProjectConnection).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.setProjectConnection).toHaveBeenCalledTimes(1));
    expect(api.setProjectConnection).toHaveBeenCalledWith("p1", "claude", {
      source: "harness-native",
      enforce: true,
      isolate_config: true,
      claude_settings: "/etc/claude/settings.json",
    });
    expect(api.clearProjectConnection).not.toHaveBeenCalled();
  });

  it("clears a binding by choosing None and saving", async () => {
    api.clearProjectConnection.mockResolvedValue({ id: "p1", name: "P", config: {} });
    renderWithClient(<SectionWithSave projectId="p1" config={config} />);
    await chooseSource("codex", "None");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.clearProjectConnection).toHaveBeenCalledWith("p1", "codex"));
    expect(api.setProjectConnection).not.toHaveBeenCalled();
  });

  it("blocks Save while an edited binding is incomplete", async () => {
    renderWithClient(<SectionWithSave projectId="p1" config={{}} />);
    await chooseSource("claude", "The harness's own configuration");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(screen.getByText("Enter a value.")).toBeInTheDocument();
  });

  it("binds a managed connection that allows the family", async () => {
    api.listManagedConnections.mockResolvedValue([
      { ...CONNECTION, harnesses: ["claude"] },
      { ...SHARED, harnesses: ["codex"] },
    ]);
    api.setProjectConnection.mockResolvedValue({ id: "p1", name: "P", config: {} });
    renderWithClient(<SectionWithSave projectId="p1" config={{}} />);
    await waitFor(() => expect(api.listManagedConnections).toHaveBeenCalled());
    await chooseSource("codex", "A managed connection");
    fireEvent.click(screen.getByRole("combobox", { name: "Codex managed connection" }));
    // Only the connection that allows Codex is offered.
    expect(screen.queryByRole("option", { name: /Team gateway/ })).toBeNull();
    fireEvent.click(await screen.findByRole("option", { name: /Org gateway/ }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(api.setProjectConnection).toHaveBeenCalledWith("p1", "codex", {
        source: "managed",
        connection_id: "c2",
        enforce: true,
      }),
    );
  });

  it("binds Copilot only to a managed connection and explains the sign-in fallback", async () => {
    api.listManagedConnections.mockResolvedValue([{ ...CONNECTION, harnesses: ["copilot"] }]);
    api.setProjectConnection.mockResolvedValue({ id: "p1", name: "P", config: {} });
    renderWithClient(<SectionWithSave projectId="p1" config={{}} />);
    await waitFor(() => expect(api.listManagedConnections).toHaveBeenCalled());
    expect(screen.getByTestId("project-connection-copilot-note")).toHaveTextContent(
      /GitHub Copilot sign-in/,
    );
    const copilot = screen.getByTestId("project-connection-copilot");
    fireEvent.click(copilot.querySelector("[role=combobox]") as HTMLElement);
    const managed = await screen.findByRole("option", { name: "A managed connection" });
    expect(screen.queryByRole("option", { name: "The harness's own configuration" })).toBeNull();
    fireEvent.click(managed);
    fireEvent.click(screen.getByRole("combobox", { name: "Copilot managed connection" }));
    fireEvent.click(await screen.findByRole("option", { name: /Team gateway/ }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(api.setProjectConnection).toHaveBeenCalledWith("p1", "copilot", {
        source: "managed",
        connection_id: "c1",
        enforce: true,
      }),
    );
  });

  it("offers no managed choice when the server has no cipher", async () => {
    api.listManagedConnections.mockResolvedValue(null);
    renderWithClient(<SectionWithSave projectId="p1" config={{}} />);
    await waitFor(() => expect(api.listManagedConnections).toHaveBeenCalled());
    const claude = screen.getByTestId("project-connection-claude");
    fireEvent.click(claude.querySelector("[role=combobox]") as HTMLElement);
    await screen.findByRole("option", { name: "None" });
    expect(screen.queryByRole("option", { name: "A managed connection" })).toBeNull();
  });
});
