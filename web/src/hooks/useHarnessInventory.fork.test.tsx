import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { Host } from "@/hooks/useHosts";

const authenticatedFetchMock = vi.hoisted(() => vi.fn());
vi.mock("@/lib/identity", () => ({ authenticatedFetch: authenticatedFetchMock }));

import { installedHarnesses, useHarnessInventory } from "./useHarnessInventory";

const HOST: Host = {
  host_id: "host_1",
  name: "laptop",
  owner: "me",
  status: "online",
  configured_harnesses: {
    "claude-native": true,
    "codex-native": "needs-auth",
    "cursor-native": "binary-missing",
  },
  gateway_inference: { "claude-native": true },
};

type Routes = Record<string, unknown | number>;

/** Route `/v1/skills` by harness and the MCP route by path; a number is an HTTP error. */
function serve(routes: Routes) {
  authenticatedFetchMock.mockImplementation(async (url: string) => {
    const parsed = new URL(url, "http://test");
    const key =
      parsed.pathname === "/v1/skills"
        ? `skills:${parsed.searchParams.get("harness")}:${parsed.searchParams.get("path")}`
        : parsed.pathname;
    const body = routes[key];
    if (body === undefined) throw new Error(`unexpected request ${url}`);
    if (typeof body === "number") return new Response("{}", { status: body });
    return Response.json(body);
  });
}

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

beforeEach(() => {
  authenticatedFetchMock.mockReset();
});

describe("the Copilot family", () => {
  const COPILOT_CLI_HOST: Host = {
    ...HOST,
    configured_harnesses: { "acp:copilot-cli": true },
  };
  const copilotPlugin = {
    id: "copilot-plugin-id",
    harness: "copilot",
    name: "review-kit",
    marketplace: "github",
    version: "2.0",
    enabled: true,
    description: null,
    skills: [],
    skill_entries: [],
    mcp_servers: ["docs"],
    mcp_entries: [{ id: "copilot-docs-id", name: "docs" }],
    has_hooks: false,
    has_commands: false,
  };

  it("is installed when either Copilot harness reports readiness", () => {
    expect(installedHarnesses(COPILOT_CLI_HOST, ["copilot"])).toEqual(["copilot"]);
    expect(
      installedHarnesses({ ...HOST, configured_harnesses: { copilot: true } }, ["copilot"]),
    ).toEqual(["copilot"]);
    expect(
      installedHarnesses({ ...HOST, configured_harnesses: { copilot: "binary-missing" } }, [
        "copilot",
      ]),
    ).toEqual([]);
  });

  it.each([
    [{}, []],
    [{ "claude-native": true }, ["claude"]],
    [{ "claude-native": false }, ["claude"]],
    [{ "claude-native": "needs-auth" }, ["claude"]],
    [{ "claude-native": "binary-missing" }, []],
    [{ copilot: "binary-missing", "acp:copilot-cli": false }, ["copilot"]],
    [{ copilot: "needs-auth", "acp:copilot-cli": "binary-missing" }, ["copilot"]],
    [{ copilot: "binary-missing", "acp:copilot-cli": "binary-missing" }, []],
  ] as const)("reads installation from any id of a family: %j", (configured, installed) => {
    const host: Host = { ...HOST, configured_harnesses: configured };
    expect(installedHarnesses(host, ["claude", "copilot"])).toEqual(installed);
  });

  it("lists one shared inventory for the Copilot family, read under the copilot id", async () => {
    serve({
      "skills:copilot:~": { skills: [{ name: "triage", description: "Sort issues" }] },
      "/v1/hosts/host_1/mcp-servers": {
        mcp_servers: [
          { name: "docs", harness: "copilot", transport: "http", scope: "user" },
          { name: "github", harness: "claude", transport: "stdio", scope: "user" },
        ],
      },
      "/v1/hosts/host_1/plugins": {
        plugins: [copilotPlugin, { ...copilotPlugin, id: "claude-id", harness: "claude" }],
      },
    });
    const { result } = renderHook(
      () =>
        useHarnessInventory(COPILOT_CLI_HOST, {
          includePluginMetadata: true,
          families: ["copilot"],
        }),
      { wrapper },
    );
    await waitFor(() => expect(result.current.status).toBe("ready"));
    expect(result.current.unavailable).toEqual([]);
    expect(result.current.context.skills).toEqual([
      { id: "copilot:triage", name: "triage", harness: "copilot", description: "Sort issues" },
    ]);
    expect(result.current.context.mcps).toEqual([
      { id: "copilot:docs", name: "docs", harness: "copilot", detail: undefined },
    ]);
    expect(result.current.context.plugins).toEqual([copilotPlugin]);
  });

  it("opts into Copilot for both inventory requests", async () => {
    serve({
      "/v1/hosts/host_1/mcp-servers": { mcp_servers: [] },
      "/v1/hosts/host_1/plugins": { plugins: [] },
    });
    const { result } = renderHook(
      () =>
        useHarnessInventory(COPILOT_CLI_HOST, {
          includePluginMetadata: true,
          families: ["copilot"],
        }),
      { wrapper },
    );
    await waitFor(() => expect(result.current.status).toBe("ready"));
    const urls = authenticatedFetchMock.mock.calls.map(([url]) => String(url));
    expect(urls).toContain("/v1/hosts/host_1/plugins?families=copilot");
    expect(urls).toContain("/v1/hosts/host_1/mcp-servers?families=copilot");
  });

  it("shows the empty state, without errors, on a host that reports no Copilot rows", async () => {
    serve({
      "/v1/hosts/host_1/mcp-servers": { mcp_servers: [] },
      "/v1/hosts/host_1/plugins": { plugins: [] },
    });
    const { result } = renderHook(
      () =>
        useHarnessInventory(
          { ...HOST, configured_harnesses: { "claude-native": true } },
          {
            includePluginMetadata: true,
            families: ["copilot"],
          },
        ),
      { wrapper },
    );
    await waitFor(() => expect(result.current.status).toBe("ready"));
    expect(result.current.unavailable).toEqual([]);
    expect(result.current.isEmpty).toBe(true);
    expect(
      authenticatedFetchMock.mock.calls.some(([url]) => String(url).includes("harness=copilot")),
    ).toBe(false);
  });
});
