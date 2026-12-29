// Windows paths in the folder picker, kept out of the upstream `WorkspacePicker.test.tsx`.

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createElement } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type * as HostWorktreesModule from "@/hooks/useHostWorktrees";
import {
  isHostAbsolutePath,
  isNavigablePath,
  joinPath,
  listingFilter,
  normalizeTypedPath,
  parentOf,
  resolveWorkspacePath,
  WorkspacePicker,
} from "./WorkspacePicker";

vi.mock("@/hooks/useHostFilesystem", () => ({
  useHostFilesystem: () => ({
    data: { entries: [], truncated: false },
    isLoading: false,
    isPlaceholderData: false,
  }),
  useCreateHostDirectory: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));
vi.mock("@/hooks/useHostWorktrees", async (importOriginal) => ({
  ...(await importOriginal<typeof HostWorktreesModule>()),
  useHostWorktrees: () => ({ data: [], isFetching: false, isPlaceholderData: false, error: null }),
}));

afterEach(cleanup);

describe("host path helpers", () => {
  it("preserves drive roots, separator style, and Windows case-insensitive matching", () => {
    expect(parentOf("C:\\")).toBeNull();
    expect(parentOf("C:\\Users\\me")).toBe("C:\\Users");
    expect(joinPath("C:\\", " child ")).toBe("C:\\child");
    expect(listingFilter("c:\\users\\alice\\pro", "C:\\Users\\Alice")).toBe("pro");
  });

  it.each(["C:\\", "D:/"])("goes up from the drive root %j to the drive list", (root) => {
    const onNavigate = vi.fn();
    render(createElement(WorkspacePicker, { hostId: "host_1", initialPath: root, onNavigate }));

    fireEvent.click(screen.getByTestId("workspace-picker-up"));

    expect(onNavigate).toHaveBeenLastCalledWith("/");
    expect(screen.getByTestId("workspace-picker-up")).toHaveProperty("disabled", true);
  });

  it("keeps POSIX backslashes as characters and comparisons case-sensitive", () => {
    expect(parentOf("/tmp/a\\b")).toBe("/tmp");
    expect(listingFilter("/TMP/pro", "/tmp")).toBeNull();
  });

  it("expands home paths without rewriting absolute resolver slash runs", () => {
    expect(normalizeTypedPath("~/src", "/Users/me")).toBe("/Users/me/src");
    expect(resolveWorkspacePath("//foo", null)).toBe("//foo");
    expect(resolveWorkspacePath("/a//b", null)).toBe("/a//b");
  });

  it("keeps the UNC prefix of a typed forward-slash share path", () => {
    expect(resolveWorkspacePath("//server/share/dir/", null)).toBe("//server/share/dir");
  });

  it("distinguishes navigable paths from unresolved relative values", () => {
    expect(isHostAbsolutePath("C:/Users/me")).toBe(true);
    expect(isNavigablePath("~/project")).toBe(true);
    expect(isNavigablePath("relative/project")).toBe(false);
  });
});
