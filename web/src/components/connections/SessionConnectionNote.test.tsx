import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { AgentInfoContent } from "@/components/AgentInfo";
import { TooltipProvider } from "@/components/ui/tooltip";

const NOTE = "The new project has no claude connection; the session keeps its claude connection.";
const labelled = { labels: { "omnigent.project_connection_note": NOTE } };

const { fetched, sidebar } = vi.hoisted(() => ({
  fetched: vi.fn((_url: string) => Promise.reject(new Error("offline"))),
  sidebar: { row: undefined as { labels: Record<string, string> } | undefined },
}));
vi.mock("@/lib/identity", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  authenticatedFetch: fetched,
}));
vi.mock("@/hooks/useSidebarData", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  useLoadedConversation: () => sidebar.row,
}));

it.each([
  ["the session snapshot has one", labelled, undefined, true],
  ["the sidebar row has one after a move", { labels: {} }, labelled, true],
  ["a later move cleared it", labelled, { labels: {} }, false],
  ["the session has none", { labels: {} }, undefined, false],
])("shows the connection note in Agent info: %s", (_case, snapshot, row, shown) => {
  sidebar.row = row;
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(["session", "conv_1"], { id: "conv_1", ...snapshot });
  render(
    <QueryClientProvider client={client}>
      <TooltipProvider>
        <AgentInfoContent agent={undefined} sessionId="conv_1" />
      </TooltipProvider>
    </QueryClientProvider>,
  );
  expect(screen.queryByText(NOTE) !== null).toBe(shown);
  expect(screen.queryByText("Model connection") !== null).toBe(shown);
  const urls = fetched.mock.calls.map(([url]) => url);
  expect(urls.filter((url) => /\/v1\/sessions\/conv_1(\?|$)/.test(url))).toEqual([]);
});
