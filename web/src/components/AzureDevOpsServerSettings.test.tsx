import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { AzureDevOpsServerState } from "@/hooks/useAzureDevOpsServer";
import { AzureDevOpsServerSettings } from "./AzureDevOpsServerSettings";

const mocks = vi.hoisted(() => ({ state: undefined as unknown }));
vi.mock("@/hooks/useAzureDevOpsServer", () => ({
  useAzureDevOpsServer: () => ({ data: mocks.state }),
}));

function renderSection(state: AzureDevOpsServerState | undefined) {
  mocks.state = state;
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <AzureDevOpsServerSettings />
    </QueryClientProvider>,
  );
}

afterEach(cleanup);

describe("AzureDevOpsServerSettings", () => {
  it("shows hosts, api versions and per-host recognition while the feature is on", () => {
    renderSection({
      enabled: true,
      hosts: [
        { authority: "devops.example.com", prefix: "tfs", api_version: null },
        { authority: "tools.example.org:8443", prefix: "", api_version: "7.0" },
      ],
      connected_hosts: [
        { host_id: "h1", name: "build-1", recognizes: true },
        { host_id: "h2", name: "build-2", recognizes: false },
      ],
    });
    const hosts = screen.getByTestId("azure-devops-server-hosts");
    expect(hosts).toHaveTextContent("devops.example.com/tfs");
    expect(hosts).toHaveTextContent("API default");
    expect(hosts).toHaveTextContent("tools.example.org:8443");
    expect(hosts).toHaveTextContent("API 7.0");
    const connected = screen.getByTestId("azure-devops-server-connected");
    expect(connected).toHaveTextContent("build-1");
    expect(connected).toHaveTextContent("Applies the server's hosts");
    expect(connected).toHaveTextContent("build-2");
    expect(connected).toHaveTextContent("Needs its own host setting");
    const group = screen.getByTestId("settings-group-azure-devops-server");
    expect(group).toHaveTextContent("Enabled.");
    expect(group).toHaveTextContent("OMNIGENT_FEATURES=-azure_devops_server");
    expect(group).not.toHaveTextContent("Feature on");
    expect(group).toHaveTextContent("az devops login --organization <url>");
  });

  it("says so when no host is configured or connected", () => {
    renderSection({ enabled: true, hosts: [], connected_hosts: [] });
    expect(screen.getByText("No Azure DevOps Server hosts configured.")).toBeInTheDocument();
    expect(screen.getByText("No hosts connected.")).toBeInTheDocument();
  });

  it("renders nothing while the feature is off or the state is not loaded", () => {
    renderSection({ enabled: false, hosts: [], connected_hosts: [] });
    expect(screen.queryByTestId("settings-group-azure-devops-server")).toBeNull();
    cleanup();
    renderSection(undefined);
    expect(screen.queryByTestId("settings-group-azure-devops-server")).toBeNull();
  });
});
