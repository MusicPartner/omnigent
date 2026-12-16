// The harness pages never show a host's low-disk warning; the host badge keeps it.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { TooltipProvider } from "@/components/ui/tooltip";
import type { Host } from "@/hooks/useHosts";
import { SettingsHarnessesSection } from "./SettingsHarnessesSection";

let hosts: Host[] = [];
vi.mock("@/hooks/useHosts", async (importActual) => ({
  ...(await importActual<Record<string, unknown>>()),
  useHosts: () => ({ data: hosts, isPending: false }),
  useHarnessStartup: () => ({ data: undefined, error: null, isPending: false }),
  useRefreshHarnessAccounts: () => ({ data: undefined, isPending: false }),
}));
vi.mock("@/hooks/useHostDiskStatus", () => ({
  useHostDiskStatus: (_id: unknown, listed: Host | null) => ({ data: listed?.disk_status ?? null }),
}));
vi.mock("@/hooks/useCuratedOutHarnesses", () => ({ useCuratedOutHarnesses: () => new Set() }));
vi.mock("@/hooks/useHarnessInventory", async (importActual) => ({
  ...(await importActual<Record<string, unknown>>()),
  useHarnessInventory: () => ({
    status: "ready",
    unavailable: [],
    mcpUnsupported: false,
    isEmpty: true,
    context: { credentials: [], mcps: [], skills: [], plugins: [] },
  }),
}));
vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => ({
    features: { harness_install: true },
    installable_harnesses: ["claude-native"],
  }),
}));
vi.mock("@/shell/NewChatDialog", () => ({ ComposerAgentIcon: () => <span /> }));

const GIB = 1024 ** 3;

function lowDiskHost(): Host {
  return {
    host_id: "h1",
    name: "my-laptop",
    owner: "me",
    status: "online",
    configured_harnesses: { "claude-native": true },
    disk_status: {
      level: "low",
      volumes: [{ path: "C:\\", free_bytes: 2 * GIB, total_bytes: 100 * GIB, level: "low" }],
    } as Host["disk_status"],
  };
}

function renderSection(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <TooltipProvider>
        <MemoryRouter initialEntries={[path]}>
          <SettingsHarnessesSection />
        </MemoryRouter>
      </TooltipProvider>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  hosts = [];
});

describe("Harnesses pages without a disk warning", () => {
  it("shows no warning banner on the harness grid", () => {
    hosts = [lowDiskHost()];
    renderSection("/settings/harnesses");
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("keeps the Machine row but shows no warning on a harness's setup page", () => {
    hosts = [lowDiskHost()];
    renderSection("/settings/harnesses/claude-native");
    expect(screen.getByText("Machine")).toBeInTheDocument();
    expect(screen.queryByRole("status")).toBeNull();
  });
});
