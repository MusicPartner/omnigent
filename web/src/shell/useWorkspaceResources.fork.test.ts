// Fork cases for the workspace root before the environment answers, kept out of the upstream
// `useWorkspaceResources.test.tsx`.

import { cleanup, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type * as TerminalsModule from "@/hooks/useTerminals";
import { useWorkspaceResources } from "./useWorkspaceResources";

vi.mock("@/hooks/useWorkspaceChangedFiles", () => ({
  useWorkspaceEnvironment: () => ({ data: undefined }),
  useWorkspaceChangedFiles: () => ({ data: undefined }),
}));
vi.mock("@/hooks/useTerminals", async (importOriginal) => ({
  ...(await importOriginal<typeof TerminalsModule>()),
  useTerminals: () => ({ terminals: [] }),
}));
afterEach(cleanup);

it.each([
  ["/home/me/repo", "/home/me/repo"],
  ["D:\\work\\repo", "D:\\work\\repo"],
  ["repo", null],
])("falls back to the bound workspace %s until the environment answers", (workspace, root) => {
  const { result } = renderHook(() =>
    useWorkspaceResources({ sessionId: "s", permissionLevel: null, workspace }),
  );
  expect(result.current.pendingWorkspaceRoot).toBe(root);
});
