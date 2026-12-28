// Fork: an automation filed in a project pinned to a managed connection lists its models.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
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
    config: { connections: { copilot: { source: "managed", connection_id: "c1", enforce: true } } },
  })),
}));
vi.mock("@/lib/connectionsApi", async (importActual) => ({
  ...(await importActual<Record<string, unknown>>()),
  listManagedConnections: vi.fn(async () => [
    {
      id: "c1",
      name: "Team",
      scope: "personal",
      harnesses: ["copilot"],
      passthrough_families: [],
      models: [],
      effective_models: { copilot: [{ id: "team-model", display_name: "Team Model" }] },
    },
  ]),
}));
const mocks = vi.hoisted(() => ({
  agents: { data: [] },
  hosts: { data: [{ host_id: "host_1", name: "laptop", status: "online" }] },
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
// Lists the model choices the dialog hands its agent picker.
vi.mock("@/shell/NewChatDialog", () => ({
  AgentHarnessPicker: ({ selectedConfigContent }: { selectedConfigContent?: ReactNode }) => {
    const choices = isValidElement<{ models?: { choices: { key: string; label: string }[] } }>(
      selectedConfigContent,
    )
      ? (selectedConfigContent.props.models?.choices ?? [])
      : [];
    return (
      <div role="listbox">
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

describe("CreateScheduledTaskDialog project connection", () => {
  it("lists the connection's models, not the host's", async () => {
    mocks.agents.data = [
      testAgent("ag_copilot", "copilot-native-ui", {
        display_name: "GitHub Copilot",
        harness: "copilot-native",
      }),
    ] as never[];
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <CapabilitiesProvider
          info={{
            ...SERVER_INFO_OFFLINE_FALLBACK,
            features: { project_connections: true },
            scheduled_task_projects: true,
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

    await waitFor(() => {
      const options = screen.queryAllByRole("option").map((option) => option.textContent);
      expect(options).toContain("Team Model");
      expect(options).not.toContain("auto");
    });
  });
});
