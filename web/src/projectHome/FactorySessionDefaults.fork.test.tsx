// Fork: a project pinned to a managed connection offers its models as the default model.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { testAgent } from "@/test/agentFixtures";
import { FactorySessionDefaults } from "./FactorySessionDefaults";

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
vi.mock("@/lib/factoryApi", async (importActual) => ({
  ...(await importActual<Record<string, unknown>>()),
  getFactorySessionDefaults: vi.fn(async () => ({
    agent_id: "ag_copilot",
    agent_name: "GitHub Copilot",
    harness: "copilot-native",
    host_id: "host_1",
    can_edit: ["model", "effort"],
    unavailable: {},
  })),
}));
const mocks = vi.hoisted(() => ({
  agents: { data: [] },
  hosts: { data: [{ host_id: "host_1", name: "laptop", status: "online" }] },
  models: { data: [{ id: "auto", displayName: "auto" }] },
}));
vi.mock("@/hooks/useAvailableAgents", () => ({ useAgentCatalog: () => mocks.agents }));
vi.mock("@/hooks/useHosts", () => ({
  useHosts: () => mocks.hosts,
  useHostModelOptions: () => mocks.models,
}));

afterEach(cleanup);

describe("FactorySessionDefaults project connection", () => {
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
          info={{ ...FALLBACK_SERVER_INFO, features: { project_connections: true } }}
        >
          <FactorySessionDefaults projectId="p_1" enabled />
        </CapabilitiesProvider>
      </QueryClientProvider>,
    );

    fireEvent.click(await screen.findByRole("combobox", { name: "Default model" }));

    await waitFor(() => {
      const options = screen.getAllByRole("option").map((option) => option.textContent);
      expect(options).toContain("Team Model");
      expect(options).not.toContain("auto");
    });
  });
});
