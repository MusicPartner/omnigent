// A host that cannot install the Copilot CLI (not Windows) gets no button and one line.

import { cleanup, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { TooltipProvider } from "@/components/ui/tooltip";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { SetupStepWire } from "@/lib/agentLabels";
import type { Host } from "@/hooks/useHosts";
import { HarnessSetupDialog } from "@/shell/HarnessSetupDialog";
import { HarnessFixDialog } from "./HarnessFixDialog";
import { SettingsHarnessesSection } from "./SettingsHarnessesSection";

vi.mock("@/hooks/useMcpServerTools", () => ({
  useMcpServerTools: () => ({ isPending: true }),
}));

vi.mock("@/hooks/useCuratedOutHarnesses", () => ({
  useCuratedOutHarnesses: () => new Set<string>(),
}));

vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => ({
    databricks_features: true,
    features: { harness_install: true },
    // The server's list says nothing about the host's platform.
    installable_harnesses: ["copilot-native", "acp:copilot-cli"],
  }),
}));

vi.mock("@/shell/NewChatDialog", () => ({
  ComposerAgentIcon: () => <span data-testid="agent-icon" />,
}));

let hosts: Host[] = [];
vi.mock("@/hooks/useHosts", async (importActual) => ({
  ...(await importActual()),
  useHosts: () =>
    useQuery({
      queryKey: ["hosts", "fork-by-hand"],
      queryFn: () => Promise.resolve(hosts),
      initialData: hosts,
    }),
  useHarnessStartup: () => ({ data: undefined, error: null, isPending: false }),
  useRefreshHarnessAccounts: () => ({ data: undefined, isPending: false }),
}));

vi.mock("@/hooks/useHarnessReport", () => ({
  useHarnessReport: () => ({ data: undefined }),
  useHarnessVersions: () => ({
    enabled: true,
    hidden: false,
    checking: false,
    checkedAt: null,
    checkWarning: null,
    checkForUpdates: () => {},
    forHarness: () => null,
  }),
}));

const INSTALL_STEP: SetupStepWire = {
  kind: "install",
  title: "Install GitHub Copilot",
  detail: "We'll install GitHub Copilot on the host for you.",
  action: "install",
  command: null,
  status_key: "installed",
};
vi.mock("@/lib/agentLabels", async (importActual) => ({
  ...(await importActual()),
  useHarnessSetupSteps: () => ({ "acp:copilot-cli": [INSTALL_STEP] }),
}));

afterEach(() => {
  cleanup();
  hosts = [];
});

function host(configured_harnesses: Record<string, boolean | string>): Host {
  return {
    host_id: "host-1",
    name: "build-box",
    owner: "example-user",
    status: "online",
    configured_harnesses,
  };
}

// A Linux host without the program leaves the ACP agent out; a Windows host always lists it.
const LINUX = () => host({ "copilot-native": "binary-missing", claude: true });
const WINDOWS = () =>
  host({ "copilot-native": "binary-missing", "acp:copilot-cli": "binary-missing", claude: true });
const LINE = "Install GitHub Copilot on build-box from github.com/github/copilot-cli";

function renderWith(ui: React.ReactNode, path = "/settings/harnesses") {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <TooltipProvider>
        <MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>
      </TooltipProvider>
    </QueryClientProvider>,
  );
}

describe.each(["copilot-native", "acp:copilot-cli"])("the %s card", (harness) => {
  it("offers Set up on a Windows host", () => {
    hosts = [WINDOWS()];
    renderWith(<SettingsHarnessesSection />);

    expect(screen.getByTestId(`harness-action-${harness}`)).toBeInTheDocument();
    expect(screen.queryByText(LINE)).not.toBeInTheDocument();
  });

  it("says what to do on a Linux host and has no button", () => {
    hosts = [LINUX()];
    renderWith(<SettingsHarnessesSection />);

    const card = screen.getByTestId(`harness-card-${harness}`);
    expect(card).toHaveTextContent(LINE);
    expect(screen.queryByTestId(`harness-action-${harness}`)).not.toBeInTheDocument();
  });
});

it("keeps Set up on a Linux host whose installed agent is not set up", () => {
  hosts = [
    host({
      "copilot-native": true,
      "acp:copilot-cli": false,
      "install-by-hand:copilot-cli": false,
    }),
  ];
  renderWith(<SettingsHarnessesSection />);

  expect(screen.getByTestId("harness-action-acp:copilot-cli")).toBeInTheDocument();
  expect(screen.queryByText(LINE)).not.toBeInTheDocument();
});

it("offers no update on a Linux host with an outdated program", () => {
  hosts = [
    host({
      "copilot-native": "version-too-low",
      "acp:copilot-cli": true,
      "install-by-hand:copilot-cli": false,
    }),
  ];
  renderWith(<SettingsHarnessesSection />, "/settings/harnesses/copilot-native");

  expect(
    screen.getByText("Update GitHub Copilot on build-box from github.com/github/copilot-cli"),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /^(Set up|Install|Update)/ }),
  ).not.toBeInTheDocument();
});

it("says what to do in the set-up checklist", () => {
  hosts = [LINUX()];
  renderWith(
    <HarnessSetupDialog
      open
      onOpenChange={() => {}}
      agentName="Copilot ACP"
      harness="acp:copilot-cli"
      host={hosts[0]}
    />,
  );

  expect(screen.getByTestId("harness-setup-empty")).toHaveTextContent(LINE);
  expect(screen.queryByTestId("harness-setup-install")).not.toBeInTheDocument();
});

it("says what to do in the fix dialog", () => {
  hosts = [LINUX()];
  renderWith(
    <HarnessFixDialog
      open
      onOpenChange={() => {}}
      mode="install"
      host={hosts[0]}
      harness="copilot-native"
      harnessLabel="GitHub Copilot"
      onFixed={() => {}}
    />,
  );

  expect(screen.getByRole("dialog")).toHaveTextContent(LINE);
  expect(screen.queryByText("omni setup")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^Install/ })).not.toBeInTheDocument();
});
