// A cited file in the root of a Windows drive is looked up in the listing of `C:/`.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";

vi.mock("@/hooks/RunnerHealthProvider", () => ({
  useSessionRunnerOnline: () => true,
  useSessionHostOnline: () => true,
}));

import { useWorkspaceFileExists } from "./useWorkspaceChangedFiles";

const fetchMock = vi.fn();

afterEach(() => {
  vi.unstubAllGlobals();
});

it.each([
  ["C:/app.py", "app.py", "/filesystem/C%3A/?"],
  ["C:/repo/src/app.py", "app.py", "/filesystem/C%3A/repo/src?"],
])("finds %s in its folder", async (path, name, listed) => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockImplementation(async () =>
    Response.json({
      object: "list",
      data: [{ id: name, object: "file", name, path: name, type: "file" }],
      has_more: false,
    }),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );

  const { result } = renderHook(() => useWorkspaceFileExists("conv_1", path, true), { wrapper });

  await waitFor(() => expect(result.current).toMatchObject({ exists: true, settled: true }));
  const urls = fetchMock.mock.calls.map(([url]) => String(url));
  expect(urls.some((url) => url.includes(listed) && url.includes("base=host"))).toBe(true);
});
