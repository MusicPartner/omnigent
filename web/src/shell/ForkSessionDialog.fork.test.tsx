// Fork cases: cloning a session of a project pinned to a managed connection lists its models, and a
// Windows source directory is no mismatch.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { TooltipProvider } from "@/components/ui/tooltip";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { checkHostDirectory } from "@/hooks/useHostFilesystem";
import { getProject } from "@/lib/projectsApi";
import { forkSession } from "@/lib/sessionsApi";
import { testAgent } from "@/test/agentFixtures";
import { ForkSessionDialog } from "./ForkSessionDialog";

vi.mock("@/lib/projectsApi", async (importActual) => ({
  ...(await importActual<Record<string, unknown>>()),
  getProject: vi.fn(async () => ({
    id: "p_1",
    name: "Work",
    config: { connections: { copilot: { source: "managed", connection_id: "c1", enforce: true } } },
  })),
}));
vi.mock("@/lib/sessionsApi", async (importActual) => ({
  ...(await importActual<Record<string, unknown>>()),
  forkSession: vi.fn(),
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
  models: { data: [{ id: "auto", displayName: "auto" }], isLoading: false },
  sourceAgent: {
    data: { id: "ag_copilot", name: "copilot-native-ui", harness: "copilot-native" },
  },
  session: {
    session: { projectId: "p_1", hostId: "host_1", harness: "copilot-native", labels: {} },
    isLoading: false,
    error: null,
  },
}));
vi.mock("@/hooks/useAvailableAgents", () => ({
  useAvailableAgents: () => mocks.agents,
  prefetchAvailableAgentDetails: vi.fn(),
}));
vi.mock("@/hooks/useAgents", () => ({ useSessionAgent: () => mocks.sourceAgent }));
vi.mock("@/hooks/useSession", async (importActual) => ({
  ...(await importActual<Record<string, unknown>>()),
  useSession: () => mocks.session,
}));
vi.mock("@/hooks/useHosts", () => ({
  useHosts: () => mocks.hosts,
  useHostModelOptions: () => mocks.models,
}));
vi.mock("@/hooks/useDirectorySessions", () => ({ useDirectorySessions: () => ({ data: [] }) }));
vi.mock("@/hooks/RunnerHealthProvider", () => ({ useRunnerHealthRegistration: () => new Map() }));
vi.mock("@/hooks/useHostFilesystem", () => ({
  useHostFilesystem: () => ({ data: undefined, isLoading: false, error: null }),
  checkHostDirectory: vi.fn(),
  hostDirectoryMissing: vi.fn(),
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function renderDialog(sourceWorkspace: string) {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <CapabilitiesProvider info={FALLBACK_SERVER_INFO}>
        <TooltipProvider>
          <MemoryRouter>
            <ForkSessionDialog
              sourceSessionId="conv_src"
              sourceWorkspace={sourceWorkspace}
              sourceHostId="host_1"
              open
              onOpenChange={vi.fn()}
            />
          </MemoryRouter>
        </TooltipProvider>
      </CapabilitiesProvider>
    </QueryClientProvider>,
  );
}

/** Open the model list of a fork that keeps the source's agent, listed as *mine* or not. */
async function openModels(mine?: true) {
  mocks.agents.data = [
    testAgent("ag_copilot", "copilot-native-ui", {
      display_name: "GitHub Copilot",
      harness: "copilot-native",
      mine,
    }),
  ] as never[];
  renderDialog("/home/me/repo");
  fireEvent.click(await screen.findByTestId("fork-session-config-model"));
}

const offered = () => screen.getAllByRole("option").map((option) => option.textContent);

describe("ForkSessionDialog", () => {
  describe("coding source (fork + start)", () => {
    it("treats a Windows source directory as unchanged, not as a mismatch", () => {
      // The source path is compared normalized (lowercase, forward slashes).
      renderDialog("D:\\Work\\Repo");
      expect(screen.queryByTestId("fork-session-mismatch-warning")).not.toBeInTheDocument();
      expect(screen.getByTestId("fork-session-reuse-dir-hint")).toBeInTheDocument();
    });
  });
});

describe("ForkSessionDialog permission mode of GitHub Copilot", () => {
  const native = mocks.sourceAgent.data;
  const session = mocks.session.session;
  afterEach(() => {
    mocks.sourceAgent.data = native;
    mocks.session.session = session;
  });

  it.each(
    ["copilot-native", "copilot", "acp:copilot-cli"].flatMap((harness) => [
      [harness, "the source's mode unsent", undefined],
      [harness, "another pick sent", "plan"],
    ]),
  )("clones %s with %s", async (harness, _case, pick) => {
    vi.mocked(checkHostDirectory).mockResolvedValue(null);
    // An unfinished clone would keep the next case's button busy.
    vi.mocked(forkSession).mockRejectedValue(new Error("stop here"));
    mocks.sourceAgent.data = { id: "ag_copilot", name: `agent-${harness}`, harness };
    mocks.session.session = {
      ...session,
      harness: harness.startsWith("acp:") ? "acp" : harness,
      labels: {
        "omnigent.copilot_permission_mode": "assisted",
        "omnigent.copilot_execution_mode": "agent",
      },
    };
    renderDialog("/home/me/repo");
    const picker = await screen.findByTestId("fork-session-config-copilot-mode");
    expect(picker).toHaveTextContent("Assisted");

    if (pick) {
      fireEvent.click(picker);
      fireEvent.click(await screen.findByRole("option", { name: /^Plan/ }));
    }
    fireEvent.click(screen.getByRole("button", { name: "Clone & start" }));
    await waitFor(() => expect(forkSession).toHaveBeenCalledTimes(1));
    expect(vi.mocked(forkSession).mock.calls[0][1]?.config?.permissionMode).toBe(pick);
  });
});

describe("ForkSessionDialog project connection", () => {
  it("lists the connection's models, not the host's", async () => {
    await openModels();

    await waitFor(() => {
      expect(offered()).toContain("Team Model");
      expect(offered()).not.toContain("auto");
    });
  });

  it("keeps the host's models for the person's own agent, as New Chat does", async () => {
    await openModels(true);

    await waitFor(() => expect(offered()).toContain("auto"));
    expect(getProject).not.toHaveBeenCalled();
  });
});
