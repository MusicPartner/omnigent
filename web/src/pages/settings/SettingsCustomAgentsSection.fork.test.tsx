import { cleanup, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

import type { ManagedAgent } from "@/hooks/useCustomAgents";
import { authenticatedFetch } from "@/lib/identity";
import { SettingsCustomAgentsSection } from "./SettingsCustomAgentsSection";

vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => ({ agent_install: true, agent_detail: true }),
}));
vi.mock("@/lib/identity", () => ({ authenticatedFetch: vi.fn() }));

afterEach(cleanup);

const agent = (id: string, harness: string): ManagedAgent => ({
  id,
  name: id,
  description: "",
  harness,
  version: 1,
  created_at: 1780000000,
  updated_at: null,
  builtin: false,
  mcp_servers: [],
  skills: [],
});

it("names a terminal harness by name, and the two Copilot versions apart", async () => {
  const yours = [agent("terminal", "copilot-native"), agent("headless", "copilot")];
  // `/v1/harnesses` answers with no rows, which leaves the built-in names.
  vi.mocked(authenticatedFetch).mockImplementation(async (input) => {
    const data = String(input).includes("scope=user") ? yours : [];
    return new Response(JSON.stringify({ data, has_more: false, last_id: null }));
  });

  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <SettingsCustomAgentsSection />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  expect(await screen.findByRole("cell", { name: "GitHub Copilot in the terminal" })).toBeTruthy();
  expect(screen.getByRole("cell", { name: "GitHub Copilot" })).toBeTruthy();
});
