// Fork cases for Windows drive paths in the New chat workspace helpers, kept out of the upstream
// `NewChatDialog.test.tsx` so its tables stay upstream content.

import { describe, expect, it } from "vitest";
import { composerWorktreeHeaderState, normalizeWorkspacePath } from "./NewChatDialog";

describe("normalizeWorkspacePath with Windows drive paths", () => {
  it.each<[string, string]>([
    ["C:\\Users\\Corey\\repo\\", "c:/users/corey/repo"],
    ["C:/Users/Corey/repo/", "c:/users/corey/repo"],
    ["C:\\", "c:/"],
  ])("normalizes %j to %j", (input, expected) => {
    expect(normalizeWorkspacePath(input)).toBe(expected);
  });
});

describe("composerWorktreeHeaderState with Windows paths", () => {
  it.each([
    {
      name: "Windows plain directory",
      workspace: "C:\\Users\\corey\\Documents",
      worktrees: [],
      worktreesResolved: true,
      branchName: "",
      autoSeededBranch: "",
      expected: {
        repositoryLabel: "Documents",
        branchLabel: "None",
        branchDescription: "Create or select a worktree",
      },
    },
    {
      name: "Windows main repository with mixed-case separators",
      workspace: "c:/users/corey/projects/alpha",
      worktrees: [
        {
          path: "C:\\Users\\corey\\projects\\alpha",
          branch: "main",
          is_main: true,
          detached: false,
        },
      ],
      worktreesResolved: true,
      branchName: "",
      autoSeededBranch: "",
      expected: {
        repositoryLabel: "alpha",
        branchLabel: "None",
        branchDescription: "Create or select a worktree from main repository branch: main",
      },
    },
  ])("describes $name without inventing repository or branch state", (input) => {
    expect(composerWorktreeHeaderState(input)).toEqual(input.expected);
  });
});
