// The permission mode of Run workflow and New space for the agents that take it as a field.
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { TooltipProvider } from "@/components/ui/tooltip";
import { useAvailableAgents } from "@/hooks/useAvailableAgents";
import { useHostFilesystem } from "@/hooks/useHostFilesystem";
import { useHostModelOptions, useHosts } from "@/hooks/useHosts";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { authenticatedFetch } from "@/lib/identity";
import type * as IdentityModule from "@/lib/identity";
import { testAgent } from "@/test/agentFixtures";

import { SessionStartPickers } from "./SessionStartControls";
import { SessionStartFields, useSessionStart } from "./SessionStartFields";

vi.mock("@/hooks/useHosts", () => ({ useHosts: vi.fn(), useHostModelOptions: vi.fn() }));
vi.mock("@/hooks/useAvailableAgents", () => ({
  useAvailableAgents: vi.fn(),
  prefetchAvailableAgentDetails: vi.fn(),
}));
vi.mock("@/hooks/useHostFilesystem", () => ({ useHostFilesystem: vi.fn() }));
vi.mock("@/lib/identity", async (importOriginal) => ({
  ...(await importOriginal<typeof IdentityModule>()),
  authenticatedFetch: vi.fn(),
}));

const COPILOT = {
  permission_modes: ["manual", "assisted", "allow-all"],
  execution_modes: ["agent", "plan", "autopilot"],
};
const DECLARED = {
  data: ["copilot-native", "copilot", "acp:copilot-cli"].map((id) => ({
    id,
    capabilities: COPILOT,
  })),
};

/** The body of each session that the form asked the server for. */
function created(): Record<string, unknown>[] {
  return vi
    .mocked(authenticatedFetch)
    .mock.calls.filter(([url, init]) => url === "/v1/sessions" && init?.method === "POST")
    .map(([, init]) => JSON.parse(String(init?.body)));
}

function Form({ as }: { as: "fields" | "pickers" }) {
  const start = useSessionStart("test");
  return (
    <>
      {as === "fields" ? (
        <SessionStartFields start={start} componentIdPrefix="test" testIdPrefix="start" />
      ) : (
        <SessionStartPickers start={start} testIdPrefix="start" />
      )}
      <button
        type="button"
        disabled={!start.ready}
        onClick={() => void start.create({ text: "Go", sendsTextOnOpen: false })}
      >
        Start
      </button>
    </>
  );
}

function open(harness: string, as: "fields" | "pickers" = "fields") {
  vi.mocked(useAvailableAgents).mockReturnValue({
    data: [testAgent("ag_1", `${harness.replace(/\W/g, "-")}-ui`, { harness })],
  } as unknown as ReturnType<typeof useAvailableAgents>);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <CapabilitiesProvider info={FALLBACK_SERVER_INFO}>
        <TooltipProvider>
          <MemoryRouter>
            <Form as={as} />
          </MemoryRouter>
        </TooltipProvider>
      </CapabilitiesProvider>
    </QueryClientProvider>,
  );
}

async function submit(count = 1) {
  fireEvent.click(screen.getByRole("button", { name: "Start" }));
  await waitFor(() => expect(created()).toHaveLength(count));
  return created()[count - 1]!;
}

async function pick(field: string, option: string) {
  fireEvent.click(await screen.findByTestId(field));
  fireEvent.click(await screen.findByRole("option", { name: option }));
}

describe("the permission mode of a session-start form", () => {
  beforeEach(() => {
    localStorage.clear();
    localStorage.setItem(
      "omnigent:recent-workspaces",
      JSON.stringify({ host_1: ["/home/you/app"] }),
    );
    vi.mocked(authenticatedFetch)
      .mockReset()
      .mockImplementation(async (url) =>
        Response.json(url === "/v1/harnesses" ? DECLARED : { id: "conv_new", items: [] }),
      );
    vi.mocked(useHosts).mockReturnValue({
      data: [{ host_id: "host_1", name: "desk", owner: "you", status: "online" }],
    } as ReturnType<typeof useHosts>);
    vi.mocked(useHostModelOptions).mockReturnValue({
      data: [],
      isLoading: false,
    } as unknown as ReturnType<typeof useHostModelOptions>);
    vi.mocked(useHostFilesystem).mockReturnValue({
      data: undefined,
      isLoading: false,
    } as unknown as ReturnType<typeof useHostFilesystem>);
  });
  afterEach(cleanup);

  it.each(["copilot-native", "copilot", "acp:copilot-cli"])(
    "starts %s in the picked modes",
    async (harness) => {
      open(harness);
      await pick("start-permission", "Assisted");
      await pick("start-execution", "Plan");
      expect(await submit()).toMatchObject({ permission_mode: "assisted", execution_mode: "plan" });
    },
  );

  it.each(["claude-sdk", "codex"])("offers %s what New Chat offers", async (harness) => {
    open(harness);
    expect(screen.queryByTestId("start-execution")).toBeNull();
    await pick("start-permission", "Refuse if I’m away");
    expect(await submit()).toMatchObject({ permission_mode: "assisted" });
  });

  it.each(["claude-native", "codex-native"])(
    "leaves %s to its launch arguments",
    async (harness) => {
      open(harness);
      expect(screen.queryByTestId("start-permission")).toBeNull();
      expect(await submit()).not.toHaveProperty("permission_mode");
    },
  );

  it("shows the modes in a message box's footer too", async () => {
    open("copilot-native", "pickers");
    fireEvent.pointerDown(await screen.findByTestId("start-permission-chip"), { button: 0 });
    fireEvent.click(screen.getByTestId("start-permission-option-assisted"));
    expect(await submit()).toMatchObject({ permission_mode: "assisted" });
  });

  it.each([
    ["start-permission", "Assisted", "Assisted", "Agent"],
    ["start-execution", "Plan", "Manual", "Plan"],
    // It works on without asking, so a person picks it again each time.
    ["start-permission", "Allow all", "Manual", "Agent"],
  ])("opens after %s %s with %s and %s", async (field, option, permission, execution) => {
    open("copilot-native");
    await pick(field, option);
    await submit();
    await waitFor(() =>
      expect(localStorage.getItem("omnigent:workflow-session-choices")).not.toBeNull(),
    );
    cleanup();
    open("copilot-native");
    expect(await screen.findByTestId("start-permission")).toHaveTextContent(permission);
    expect(screen.getByTestId("start-execution")).toHaveTextContent(execution);
  });
});
