// The server hides the headless `copilot` built-in by name; New Chat offers the native entry.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { partitionPickerEntries } from "@/lib/agentGrouping";
import { sidebarConfig } from "@/lib/sidebarConfig";
import { useAvailableAgents } from "./useAvailableAgents";
import { SidebarDataProvider } from "./useSidebarData";

const OLD_ROW = "ag_old_copilot";
const PINNED = { pinnedAgentIds: [OLD_ROW] };

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const info = { ...FALLBACK_SERVER_INFO, agent_install: true, agent_detail: true };
  return (
    <QueryClientProvider client={client}>
      <SidebarDataProvider config={{ ...sidebarConfig, sharedAvailable: false }}>
        <CapabilitiesProvider info={info}>{children}</CapabilitiesProvider>
      </SidebarDataProvider>
    </QueryClientProvider>
  );
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it.each([
  ["nobody owns a copilot agent", []],
  ["the person owns a copilot agent", [{ id: "ag_own", name: "copilot", harness: "copilot" }]],
])("a project default on the hidden Copilot row is absent when %s", async (_, own) => {
  const answer = (url: string): unknown => {
    if (url === "/v1/agents")
      return {
        data: [
          {
            id: "ag_native",
            name: "copilot-native-ui",
            harness: "copilot-native",
            builtin: true,
          },
          { id: "ag_acp", name: "copilot-cli", harness: "acp:copilot-cli", builtin: true },
        ],
        suppressed_agent_names: ["copilot"],
      };
    if (url.startsWith("/v1/agents?scope=user")) return { data: own };
    // The detail route still returns the hidden row, and an old session still names it.
    if (url === `/v1/agents/${OLD_ROW}`)
      return { id: OLD_ROW, name: "copilot", harness: "copilot", builtin: true };
    if (url.startsWith("/v1/sessions") && !url.includes("pinned=true"))
      return {
        data: [{ id: "s1", agent_id: OLD_ROW, agent_name: "copilot", permission_level: 4 }],
      };
    return { data: [] };
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => new Response(JSON.stringify(answer(url)))),
  );

  const { result } = renderHook(() => ({ ...useAvailableAgents(PINNED) }), { wrapper });

  await waitFor(() => expect(result.current.pinnedAgentStatus).toEqual({ [OLD_ROW]: "absent" }));
  const { harnesses, agents } = partitionPickerEntries(result.current.data ?? []);
  expect(harnesses.map((agent) => agent.display_name)).toEqual([
    "GitHub Copilot in the terminal",
    "Copilot ACP",
  ]);
  expect(agents.map((agent) => agent.id)).toEqual(own.map((agent) => agent.id));
});
