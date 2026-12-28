import { describe, expect, it } from "vitest";

import { driveBreadcrumbItems, workspaceBreadcrumbSeparator } from "./workspaceBreadcrumbs";

describe("driveBreadcrumbItems", () => {
  it("keeps a backslash Windows drive path native and segment-addressable", () => {
    expect(driveBreadcrumbItems("C:\\Temp\\Share", null, "")).toEqual([
      { label: "C:", path: "C:\\" },
      { label: "Temp", path: "C:\\Temp" },
      { label: "Share", path: "C:\\Temp\\Share" },
    ]);
    expect(
      driveBreadcrumbItems("C:\\Temp\\Share", null, "")
        ?.map(({ label }) => label)
        .join(workspaceBreadcrumbSeparator("C:\\Temp\\Share")),
    ).toBe("C:\\Temp\\Share");
  });

  it("keeps forward-slash Windows drive paths in their original syntax", () => {
    expect(driveBreadcrumbItems("C:/Temp/Share", null, "")).toEqual([
      { label: "C:", path: "C:/" },
      { label: "Temp", path: "C:/Temp" },
      { label: "Share", path: "C:/Temp/Share" },
    ]);
    expect(workspaceBreadcrumbSeparator("C:/Temp/Share")).toBe("/");
  });

  it.each(["", "/", "/home/alice/repo", "relative/path"])("leaves %o to the caller", (path) => {
    expect(driveBreadcrumbItems(path, "/home/alice", "alice")).toBeNull();
  });

  it("recognizes Windows home descendants case-insensitively", () => {
    expect(driveBreadcrumbItems("C:\\Users\\Alice\\repo", "c:\\users\\alice", "alice")).toEqual([
      { label: "alice", path: "c:\\users\\alice" },
      { label: "repo", path: "c:\\users\\alice\\repo" },
    ]);
  });
});
