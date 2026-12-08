// The grid shows a host's low-disk warning as a banner; the setup page keeps its Machine row.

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

function hostAt(level: "normal" | "low" | "critical"): Host {
  return {
    host_id: "h1",
    name: "my-laptop",
    owner: "me",
    status: "online",
    configured_harnesses: { "claude-native": true },
    disk_status: {
      level,
      volumes: [{ path: "C:\\", free_bytes: 2 * GIB, total_bytes: 100 * GIB, level }],
    } as Host["disk_status"],
  };
}

function renderGrid(path = "/settings/harnesses") {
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

describe("Harnesses grid disk warning", () => {
  it.each([
    ["low", "Disk space is low"],
    ["critical", "Disk almost full"],
  ] as const)("shows a %s disk as a banner without the Machine row", (level, text) => {
    hosts = [hostAt(level)];
    renderGrid();
    const banner = screen.getByRole("status");
    expect(banner).toHaveTextContent(text);
    expect(banner).toHaveTextContent("C:\\: 2.0 GiB free of 100 GiB.");
    expect(banner).toHaveTextContent("Free space to keep git writes and sessions working.");
    expect(banner).toHaveClass("mb-6", "border-amber-500/40");
    expect(screen.getAllByText("Machine")).toHaveLength(1); // the host picker label only
  });

  it("shows no banner while the disk is fine", () => {
    hosts = [hostAt("normal")];
    renderGrid();
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.getAllByText("Machine")).toHaveLength(1); // the host picker label only
  });

  it("keeps the Machine row with the warning on a harness's setup page", () => {
    hosts = [hostAt("low")];
    renderGrid("/settings/harnesses/claude-native");
    expect(screen.getByText("Machine")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Disk space is low");
  });
});
