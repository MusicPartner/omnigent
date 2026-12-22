import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { CentralSetting } from "@/lib/forkCentralSettings";
import {
  useCentralSettingHosts,
  useCentralSettings,
  useSaveCentralSetting,
} from "./forkCentralSettings";

const fetchMock = vi.hoisted(() => vi.fn());
vi.mock("@/lib/identity", () => ({ authenticatedFetch: fetchMock }));

const setting = {
  name: "credentials_fail_closed",
  title: "Fail closed on credentials",
  description: "Stop runners that cannot read their credentials.",
  value_type: "bool",
  modes: ["host_decides", "enforced"],
  mode: "host_decides",
  value: false,
  allowed_values: [true],
  pinned: false,
  pinned_source: null,
  pinned_key: null,
  applies: "new_sessions",
  stricter_locally: false,
  host_summary: { total: 0, applies: 0, unsupported: 0, exceptions: [], exceptions_total: 0 },
} as CentralSetting;

const savedSetting = { ...setting, mode: "enforced", value: true } as CentralSetting;

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function wrapperWith(client: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

function newClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
}

beforeEach(() => {
  fetchMock.mockReset();
});

describe("useCentralSettings", () => {
  it("asks for the settings of the types this page shows", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { settings: [setting] }));
    const { result } = renderHook(() => useCentralSettings(), {
      wrapper: wrapperWith(newClient()),
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(fetchMock).toHaveBeenCalledWith(
      "/v1/central-settings?value_type=bool&value_type=string_list&value_type=number&value_type=text",
    );
    expect(result.current.data).toEqual([setting]);
  });

  it("does not fetch while disabled", () => {
    renderHook(() => useCentralSettings({ enabled: false }), {
      wrapper: wrapperWith(newClient()),
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("useCentralSettingHosts", () => {
  const query = {
    name: "credentials_fail_closed",
    status: "unsupported" as const,
    query: "build",
    offset: 50,
    limit: 50,
  };

  it("reads one filtered page of the host list", async () => {
    const hostPage = { name: query.name, total: 1, offset: 50, limit: 50, hosts: [] };
    fetchMock.mockResolvedValue(jsonResponse(200, hostPage));
    const { result } = renderHook(() => useCentralSettingHosts(query), {
      wrapper: wrapperWith(newClient()),
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(fetchMock).toHaveBeenCalledWith(
      "/v1/central-settings/credentials_fail_closed/hosts?status=unsupported&q=build&offset=50&limit=50",
    );
    expect(result.current.data).toEqual(hostPage);
  });

  it("does not fetch while disabled", () => {
    renderHook(() => useCentralSettingHosts(query, { enabled: false }), {
      wrapper: wrapperWith(newClient()),
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("reports a failed page with its status", async () => {
    fetchMock.mockResolvedValue(jsonResponse(404, { detail: "no central setting" }));
    const { result } = renderHook(() => useCentralSettingHosts(query), {
      wrapper: wrapperWith(newClient()),
    });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.error?.message).toMatch(/^404\b/);
  });
});

describe("useSaveCentralSetting", () => {
  it("PUTs the mode and value and replaces the cached setting with the response", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, savedSetting));
    const client = newClient();
    client.setQueryData(["central-settings"], [setting]);
    const { result } = renderHook(() => useSaveCentralSetting(), { wrapper: wrapperWith(client) });

    await result.current.mutateAsync({
      name: "credentials_fail_closed",
      update: { mode: "enforced", value: true },
    });

    expect(fetchMock).toHaveBeenCalledWith(
      "/v1/central-settings/credentials_fail_closed",
      expect.objectContaining({
        method: "PUT",
        retryRateLimited: true,
        replaces: "central-setting:credentials_fail_closed",
        body: JSON.stringify({ mode: "enforced", value: true }),
      }),
    );
    expect(client.getQueryData(["central-settings"])).toEqual([savedSetting]);
  });

  it("rejects with the server's message on 409, shown inline by the row", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(409, { error: { message: "Pinned by the server configuration." } }),
    );
    const { result } = renderHook(() => useSaveCentralSetting(), {
      wrapper: wrapperWith(newClient()),
    });
    await expect(
      result.current.mutateAsync({
        name: "credentials_fail_closed",
        update: { mode: "enforced", value: true },
      }),
    ).rejects.toThrow("Pinned by the server configuration.");
  });
});
