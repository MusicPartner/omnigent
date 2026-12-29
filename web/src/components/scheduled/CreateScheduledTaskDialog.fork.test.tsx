// Fork: an automation filed in a project pinned to a managed connection lists its models.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { isValidElement, type ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SERVER_INFO_OFFLINE_FALLBACK } from "@/lib/bootCapabilities";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { testAgent } from "@/test/agentFixtures";
import { CreateScheduledTaskDialog } from "./CreateScheduledTaskDialog";

vi.mock("@/lib/projectsApi", async (importActual) => ({
  ...(await importActual<Record<string, unknown>>()),
  getProject: vi.fn(async () => ({
    id: "p_1",
    name: "Work",
    config: {
      connections: Object.fromEntries(
        ["claude", "codex", "copilot"].map((family) => [
          family,
          { source: "managed", connection_id: "c1", enforce: true },
        ]),
      ),
    },
  })),
}));
vi.mock("@/lib/connectionsApi", async (importActual) => ({
  ...(await importActual<Record<string, unknown>>()),
  listManagedConnections: vi.fn(async () => [
    {
      id: "c1",
      name: "Team",
      scope: "personal",
      harnesses: ["claude", "codex", "copilot"],
      passthrough_families: [],
      models: [],
      effective_models: { copilot: [{ id: "team-model", display_name: "Team Model" }] },
    },
  ]),
}));
const mocks = vi.hoisted(() => ({
  agents: { data: [] },
  hosts: {
    data: [
      {
        host_id: "host_1",
        name: "laptop",
        status: "online",
        configured_harnesses: {} as Record<string, unknown>,
      },
    ],
  },
  models: { data: [{ id: "auto", displayName: "auto" }] },
  projects: { data: [{ id: "p_1", name: "Work", icon: null }], isSuccess: true },
}));
vi.mock("@/hooks/useAvailableAgents", () => ({ useAvailableAgents: () => mocks.agents }));
vi.mock("@/hooks/useHosts", () => ({
  useHosts: () => mocks.hosts,
  useHostModelOptions: () => mocks.models,
}));
vi.mock("@/hooks/useHostWorktrees", () => ({ useHostWorktrees: () => ({ data: [] }) }));
vi.mock("@/hooks/usePolicies", () => ({ usePolicyRegistry: () => ({ data: [] }) }));
vi.mock("@/hooks/useSavedWorkflows", () => ({
  useSavedWorkflows: () => ({ workflows: [], refresh: () => {} }),
}));
vi.mock("@/hooks/useScheduledTasks", () => ({
  useCreateScheduledTask: () => ({ isPending: false }),
  useUpdateScheduledTask: () => ({ isPending: false }),
}));
vi.mock("@/hooks/useConversations", async (importActual) => ({
  ...(await importActual<Record<string, unknown>>()),
  useProjects: () => mocks.projects,
  useSetConversationMuted: () => ({ mutateAsync: vi.fn() }),
}));
// Lists the model choices and the host's states that the dialog hands its agent picker.
vi.mock("@/shell/NewChatDialog", () => ({
  AgentHarnessPicker: ({
    host,
    selectedConfigContent,
  }: {
    host?: { configured_harnesses?: object };
    selectedConfigContent?: ReactNode;
  }) => {
    const choices = isValidElement<{ models?: { choices: { key: string; label: string }[] } }>(
      selectedConfigContent,
    )
      ? (selectedConfigContent.props.models?.choices ?? [])
      : [];
    return (
      <div role="listbox" data-states={JSON.stringify(host?.configured_harnesses)}>
        {choices.map((choice) => (
          <div key={choice.key} role="option" aria-selected={false}>
            {choice.label}
          </div>
        ))}
      </div>
    );
  },
}));

afterEach(cleanup);

function renderInProject() {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <CapabilitiesProvider
        info={{
          ...SERVER_INFO_OFFLINE_FALLBACK,
          scheduled_task_projects: true,
          scheduled_task_harness_settings: true,
        }}
      >
        <MemoryRouter>
          <CreateScheduledTaskDialog
            open
            onOpenChange={vi.fn()}
            initialProject={{ id: "p_1", name: "Work" }}
          />
        </MemoryRouter>
      </CapabilitiesProvider>
    </QueryClientProvider>,
  );
}

describe("CreateScheduledTaskDialog for GitHub Copilot", () => {
  it.each([
    ["copilot-native-ui", "copilot-native"],
    ["Copilot SDK", "copilot"],
    ["copilot-cli", "acp:copilot-cli"],
    ["copilot-cli--review", "acp:copilot-cli--review"],
  ])("starts a new automation of %s in a mode that nobody has to watch", async (name, harness) => {
    mocks.agents.data = [testAgent("ag_copilot", name, { harness })] as never[];
    renderInProject();

    const permission = await screen.findByTestId("task-permission-trigger");
    expect(permission).toHaveTextContent("Assisted");
    fireEvent.keyDown(permission, { key: "Enter" });
    // This server does not take a mode that skips approval.
    expect(screen.getAllByRole("option").map((option) => option.textContent)).toEqual(
      expect.arrayContaining(["Manual", "Assisted", "Plan"]),
    );
    expect(screen.queryByRole("option", { name: "Allow all" })).toBeNull();
  });
});

describe("CreateScheduledTaskDialog project connection", () => {
  it("lists the connection's models, not the host's", async () => {
    mocks.agents.data = [
      testAgent("ag_copilot", "copilot-native-ui", {
        display_name: "GitHub Copilot",
        harness: "copilot-native",
      }),
    ] as never[];
    renderInProject();

    await waitFor(() => {
      const options = screen.queryAllByRole("option").map((option) => option.textContent);
      expect(options).toContain("Team Model");
      expect(options).not.toContain("auto");
    });
  });

  it.each([
    ["claude", "claude-native", "claude-sdk"],
    ["codex", "codex-native", "codex"],
    ["copilot", "copilot-native", "copilot", "acp:copilot-cli"],
  ])("needs no sign-in on the machine for what the %s connection serves", async (_, ...ids) => {
    const states = (state: unknown) => Object.fromEntries(ids.map((id) => [id, state]));
    // Another harness that is signed out, and an outdated program, stay as they are.
    const others = { "cursor-native": "needs-auth", "pi-native": "version-too-low" };
    mocks.hosts.data[0].configured_harnesses = { ...states("needs-auth"), ...others };
    renderInProject();

    await waitFor(() =>
      expect(JSON.parse(screen.getByRole("listbox").dataset.states ?? "{}")).toEqual({
        ...states(true),
        ...others,
      }),
    );
  });
});
