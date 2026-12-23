import { describe, expect, it } from "vitest";

import { inSourceSpelling, spelledWorkspacePath } from "./forkWorkspaceSpelling";

describe("spelledWorkspacePath", () => {
  it.each([
    ["D:\\Work\\App\\", "D:/Work/App"],
    ["D:/Work/App-worktrees/Fix-Login", "D:/Work/App-worktrees/Fix-Login"],
    ["C:\\", "C:/"],
    ["/Users/a/Proj/", "/Users/a/Proj"],
    ["  ", null],
  ])("spells %j as %j", (path, spelled) => {
    expect(spelledWorkspacePath(path)).toBe(spelled);
  });
});

describe("inSourceSpelling", () => {
  const repo = "D:/Work/App";
  const worktree = "D:/Work/App-worktrees/Fix";

  it.each([
    ["the repo in another case", "d:/work/app", repo],
    ["the worktree with backslashes", "D:\\work\\app-worktrees\\fix\\", worktree],
    ["another Windows directory", "D:/Work/Other", "D:/Work/Other"],
    // Only a Windows drive path ignores case.
    ["a POSIX path", "/work/app", "/work/app"],
    ["no path", "", ""],
  ])("answers for %s", (_case, path, expected) => {
    expect(inSourceSpelling(path, null, repo, worktree)).toBe(expected);
  });

  it("leaves a POSIX path that differs from the source only by case", () => {
    expect(inSourceSpelling("/Work/App", "/work/app")).toBe("/Work/App");
  });
});
