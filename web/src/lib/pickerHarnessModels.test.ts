import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AvailableAgent } from "@/hooks/useAvailableAgents";
import type { Host } from "@/hooks/useHosts";
import type { ManagedConnection } from "@/lib/connectionsApi";
import {
  fetchAcpModelOptions,
  hostListsModels,
  isPickerModelHarnessAgent,
  nativeCatalogDefaultModel,
  pickerEntryModelSummary,
  pickerHarnessEffortOptions,
  pickerHarnessModelOverride,
  pickerHarnessModelSummary,
  pickerModelHarness,
  projectPickerModels,
  useForkProjectHarnessModels,
  usePickerHarnessModels,
  useProjectHarnessModels,
} from "@/lib/pickerHarnessModels";
import { isRetryableRequestError } from "@/lib/queryRetry";
import type { NativeModelOption } from "@/lib/types";

const fetchMock = vi.hoisted(() => vi.fn());
vi.mock("@/lib/identity", () => ({ authenticatedFetch: fetchMock }));
const project = vi.hoisted(() => ({ connections: true, read: vi.fn() }));
vi.mock("@/lib/projectsApi", () => ({ getProject: project.read }));
const list = vi.hoisted(() => {
  const state = { rows: [] as object[], useAvailableAgents: vi.fn() };
  state.useAvailableAgents.mockImplementation(() => ({ data: state.rows }));
  return state;
});
vi.mock("@/hooks/useAvailableAgents", () => ({ useAvailableAgents: list.useAvailableAgents }));
vi.mock("@/hooks/useConnections", () => ({
  useConnectionsEnabled: () => project.connections,
  useManagedConnections: () => ({
    data: [{ id: "team", effective_models: { copilot: [{ id: "openai:gpt-5", default: true }] } }],
    isLoading: false,
  }),
}));

function agent(harness: string | null, mine?: true): AvailableAgent {
  return { name: "x", harness, ...(mine ? { mine } : {}) } as unknown as AvailableAgent;
}

const models = [
  { id: "auto", displayName: "auto", isDefault: true },
  { id: "gpt-5", displayName: "GPT-5" },
] as NativeModelOption[];

describe("picker harness models", () => {
  it("does not fall back to host models for a missing managed connection", () => {
    const config = {
      connections: {
        copilot: { source: "managed", connection_id: "team" },
        codex: { models: ["first", "second"] },
      },
    };
    expect(projectPickerModels(config, "copilot", [])).toEqual([]);
    expect(projectPickerModels(config, "claude", [])).toBeUndefined();
    expect(projectPickerModels(config, "codex", [])).toBeUndefined();
  });
  it.each(["claude", "codex"] as const)("keeps the native %s catalog on passthrough", (family) => {
    const config = { connections: { [family]: { source: "managed", connection_id: "team" } } };
    const connection = {
      id: "team",
      passthrough_families: [family],
      effective_models: { [family]: [{ id: "gateway-model" }] },
    } as ManagedConnection;
    expect(projectPickerModels(config, family, [connection]) ?? models).toBe(models);
  });

  it("loads host models for ACP harness entries only", () => {
    expect(pickerModelHarness(agent("acp:copilot-cli"))).toBe("acp:copilot-cli");
    expect(pickerModelHarness(agent("acp:copilot-cli", true))).toBeNull();
    expect(pickerModelHarness(agent("copilot"))).toBeNull();
    expect(pickerModelHarness(agent("claude-native"))).toBeNull();
    expect(pickerModelHarness(null)).toBeNull();
  });

  it("suppresses the Agent SDK switcher for ACP entries only", () => {
    expect(isPickerModelHarnessAgent(agent("acp:copilot-cli"))).toBe(true);
    expect(isPickerModelHarnessAgent(agent("codex"))).toBe(false);
  });

  it("labels the pill with the picked or default model", () => {
    expect(pickerHarnessModelSummary(models, "gpt-5")).toBe("GPT-5");
    expect(pickerHarnessModelSummary(models, "")).toBe("auto");
    expect(pickerHarnessModelSummary([], "")).toBe("Default");
  });

  it("sends only a picked model that the catalog still offers", () => {
    expect(pickerHarnessModelOverride(agent("acp:copilot-cli"), models, "gpt-5")).toBe("gpt-5");
    expect(pickerHarnessModelOverride(agent("acp:copilot-cli"), models, "")).toBeNull();
    expect(pickerHarnessModelOverride(agent("acp:copilot-cli"), models, "stale")).toBeNull();
    expect(pickerHarnessModelOverride(agent("acp:copilot-cli"), [], "gpt-5")).toBeNull();
    expect(pickerHarnessModelOverride(agent("claude-native"), models, "gpt-5")).toBeNull();
  });

  it("offers no effort without a declared family", () => {
    expect(pickerHarnessEffortOptions(undefined)).toEqual([]);
    expect(pickerHarnessEffortOptions("openai").length).toBeGreaterThan(0);
  });
});

describe("native catalog default and entry summary", () => {
  const catalog: NativeModelOption[] = [
    { id: "haiku", model: "claude-haiku-4-5", displayName: "Haiku 4.5" },
    { id: "opus", model: "claude-opus-4-1", displayName: "Opus 4.1", isDefault: true },
  ];

  it("pins the catalog default only for the native CLIs", () => {
    expect(nativeCatalogDefaultModel("claude-native", catalog)).toBe("claude-opus-4-1");
    expect(nativeCatalogDefaultModel("codex-native", catalog)).toBe("claude-opus-4-1");
    expect(nativeCatalogDefaultModel("copilot-sdk", catalog)).toBeNull();
    expect(nativeCatalogDefaultModel(undefined, catalog)).toBeNull();
  });

  it("falls back to the row id when the catalog default has no model id", () => {
    const rows: NativeModelOption[] = [{ id: "fast", isDefault: true }];
    expect(nativeCatalogDefaultModel("codex-native", rows)).toBe("fast");
  });

  it("shows the picked model only on the selected entry, else Default", () => {
    const copilot = agent("acp:copilot-cli");
    expect(pickerEntryModelSummary(copilot, true, catalog, "haiku")).toBe(
      pickerHarnessModelSummary(catalog, "haiku"),
    );
    expect(pickerEntryModelSummary(copilot, false, catalog, "haiku")).toBe("Default");
    expect(pickerEntryModelSummary(copilot, true, [], "")).toBe("Default");
    expect(pickerEntryModelSummary(agent("codex"), true, catalog, "haiku")).toBeNull();
  });

  it.each([
    { status: "online", readiness: true, lists: true },
    { status: "online", readiness: undefined, lists: true },
    { status: "online", readiness: "cli-unresponsive", lists: true },
    { status: "online", readiness: "needs-auth", lists: false },
    { status: "online", readiness: false, lists: false },
    { status: "offline", readiness: true, lists: false },
  ])("asks a $status host with readiness $readiness for models: $lists", (row) => {
    const configured = row.readiness === undefined ? {} : { "acp:copilot-cli": row.readiness };
    const host = { status: row.status, configured_harnesses: configured } as unknown as Host;
    expect(hostListsModels(host, "acp:copilot-cli")).toBe(row.lists);
  });

  it("asks no host for models when the session runs in a sandbox", () => {
    expect(hostListsModels(undefined, "acp:copilot-cli")).toBe(false);
  });
});

describe("a project's Copilot connection", () => {
  const bound = { connections: { copilot: { source: "managed", connection_id: "team" } } };
  it.each([
    { harness: "copilot-native", config: bound, native: ["openai:gpt-5"], acp: [] },
    { harness: "copilot-native", config: {}, native: undefined, acp: [] },
    { harness: "acp:copilot-cli", config: bound, native: undefined, acp: ["openai:gpt-5"] },
    { harness: "acp:copilot-cli--review", config: bound, native: undefined, acp: ["openai:gpt-5"] },
  ])("gives $harness its models: $native / $acp", ({ harness, config, native, acp }) => {
    const { result } = renderHook(
      () =>
        usePickerHarnessModels(agent(harness), undefined, {
          hostId: null,
          config,
          pickedModel: "",
        }),
      {
        wrapper: ({ children }: { children: ReactNode }) =>
          createElement(QueryClientProvider, { client: new QueryClient() }, children),
      },
    );
    expect(result.current.copilot?.map((model) => model.id)).toEqual(native);
    expect(result.current.models.map((model) => model.id)).toEqual(acp);
  });
});

describe("reading a project for its connection", () => {
  afterEach(() => {
    project.connections = true;
    project.read.mockReset();
  });
  const read = (harness: string) =>
    renderHook(() => useProjectHarnessModels(agent(harness), "p_1"), {
      wrapper: ({ children }: { children: ReactNode }) =>
        createElement(QueryClientProvider, { client: new QueryClient() }, children),
    });

  it.each([
    { connections: false, harness: "claude-native" },
    { connections: false, harness: "cursor-native" },
    { connections: true, harness: "cursor-native" },
  ])("reads and waits for nothing: flag $connections, $harness", ({ connections, harness }) => {
    project.connections = connections;
    const { result } = read(harness);

    expect(project.read).not.toHaveBeenCalled();
    expect(result.current.loading).toBeUndefined();
  });

  it("stops waiting when the project cannot be read", async () => {
    project.read.mockRejectedValue(new Error("refused"));
    const { result } = read("claude-native");
    expect(result.current.loading).toBe(true);

    await waitFor(() => expect(result.current.loading).toBeUndefined());
    expect(result.current.models).toBeUndefined();
  });
});

describe("the agent a fork keeps", () => {
  afterEach(() => {
    project.read.mockReset();
    list.useAvailableAgents.mockClear();
  });
  const own = { id: "ag_own", name: "helper", mine: true as const };
  const server = { id: "ag_server", name: "helper" };
  const source = { name: "helper (fork ag_1)", harness: null };

  it.each([
    { kept: "your own agent", agent: source, rows: [own], level: null, reads: 0 },
    { kept: "your own, listed", agent: own, rows: [], level: null, reads: 0 },
    { kept: "a name two agents carry", agent: source, rows: [server, own], level: null, reads: 1 },
    { kept: "an agent not listed", agent: source, rows: [], level: null, reads: 1 },
    { kept: "another person's session", agent: source, rows: [own], level: 2, reads: 1 },
  ])("reads the project for $kept: $reads", ({ agent: kept, rows, level, reads }) => {
    list.rows = rows;
    project.read.mockResolvedValue({ config: {} });

    renderHook(
      () =>
        useForkProjectHarnessModels(
          { harness: null, ...kept },
          { projectId: "p_1", permissionLevel: level },
          "claude-native",
        ),
      {
        wrapper: ({ children }: { children: ReactNode }) =>
          createElement(QueryClientProvider, { client: new QueryClient() }, children),
      },
    );

    expect(project.read).toHaveBeenCalledTimes(reads);
    // A row of the list, or another person's session, needs no list.
    const asks = kept === source && level === null;
    expect(list.useAvailableAgents).toHaveBeenLastCalledWith({ enabled: asks });
  });
});

describe("ACP model options", () => {
  it("asks the slug-keeping route, since the generic route drops the agent slug", async () => {
    const rows = [{ id: "auto", model: "auto", displayName: "Auto", isDefault: true }];
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ models: rows })));

    await expect(fetchAcpModelOptions("host 1", "copilot-cli")).resolves.toEqual(rows);
    expect(fetchMock).toHaveBeenCalledWith("/v1/hosts/host%201/acp-model-options/copilot-cli");
  });

  it("fails on an error status so the picker falls back", async () => {
    fetchMock.mockResolvedValueOnce(new Response("{}", { status: 502, statusText: "Bad Gateway" }));

    await expect(fetchAcpModelOptions("h", "copilot-cli")).rejects.toMatchObject({ status: 502 });
  });

  it("reports a lasting refusal as one the query does not retry", async () => {
    fetchMock.mockResolvedValueOnce(new Response("{}", { status: 404, statusText: "Not Found" }));

    const error = await fetchAcpModelOptions("h", "copilot-cli").catch((caught: unknown) => caught);
    expect(isRetryableRequestError(error)).toBe(false);
  });
});
