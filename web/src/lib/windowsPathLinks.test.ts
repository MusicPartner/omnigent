import { describe, expect, it } from "vitest";
import {
  rewriteFileUriLinks,
  splitWorkspaceFileCitation,
} from "@/components/ai-elements/streamdown-security";
import {
  browseLocationBase,
  joinBrowseLocation,
  looksLikeWorkspaceFilePath,
  resolveChatFilePath,
} from "@/hooks/useWorkspaceChangedFiles";
import {
  isAbsoluteHostLocation,
  isWindowsAbsolutePath,
  isWindowsDriveRoot,
  normalizeWindowsPath,
  pathBasename,
  relativeToWindowsRoot,
  resolveWindowsChatPath,
  uncBrowseSegment,
  windowsDriveSpelling,
  windowsDriveWorkspaceKey,
  windowsParentLocation,
} from "./windowsPathLinks";

describe("pathBasename", () => {
  it.each([
    ["/Users/me/repo/", "repo"],
    ["C:\\Users\\me\\repo", "repo"],
    ["C:/Users/me/repo/", "repo"],
    ["", undefined],
  ])("returns the last name of %j as %j", (input, expected) => {
    expect(pathBasename(input)).toBe(expected);
  });
});

describe("windowsDriveWorkspaceKey", () => {
  it.each([
    ["C:\\Users\\Corey\\repo\\", "c:/users/corey/repo"],
    ["C:/Users/Corey/repo/", "c:/users/corey/repo"],
    ["C:\\", "c:/"],
  ])("keys %j as %j", (input, expected) => {
    expect(windowsDriveWorkspaceKey(input)).toBe(expected);
  });

  it.each(["/Users/me/repo", "\\\\server\\share", "C:repo", ""])(
    "leaves %j to the POSIX normalization",
    (input) => {
      expect(windowsDriveWorkspaceKey(input)).toBeNull();
    },
  );
});

describe("uncBrowseSegment", () => {
  it("sends a UNC location as encoded backslashes", () => {
    expect(uncBrowseSegment("//server/share/my dir/a.txt")).toBe(
      "%5C%5Cserver/share/my%20dir/a.txt",
    );
  });

  it.each(["/etc/hosts", "C:/repo", "src/a.ts", "//server", "///x/y", ""])(
    "leaves %j to the POSIX and drive encoding",
    (location) => {
      expect(uncBrowseSegment(location)).toBeNull();
    },
  );

  it("is what the chat link of a UNC path browses", () => {
    const link = resolveWindowsChatPath("\\\\server\\share\\a.txt", "C:/repo");
    expect(uncBrowseSegment(link?.path ?? "")).toBe("%5C%5Cserver/share/a.txt");
  });
});

describe("isWindowsAbsolutePath", () => {
  it.each([
    "C:\\repo\\src\\app.py",
    "C:/repo/src/app.py",
    "d:\\x",
    "\\\\server\\share\\file.txt",
    "C:\\My Docs\\Design Notes.md",
  ])("accepts %s", (text) => {
    expect(isWindowsAbsolutePath(text)).toBe(true);
  });

  it.each([
    "",
    "a:b",
    "C:",
    "C:\\",
    "C:foo",
    "c://host/x",
    "https://example.com/a",
    "/usr/bin/env",
    "src/app.py",
    "\\\\server",
    "\\\\server\\",
    "mailto:me@example.com",
  ])("rejects %j", (text) => {
    expect(isWindowsAbsolutePath(text)).toBe(false);
  });
});

describe("isAbsoluteHostLocation", () => {
  it("accepts POSIX, drive and UNC paths only", () => {
    expect(isAbsoluteHostLocation("/usr/bin")).toBe(true);
    expect(isAbsoluteHostLocation("C:/a")).toBe(true);
    expect(isAbsoluteHostLocation("\\\\s\\h\\f")).toBe(true);
    expect(isAbsoluteHostLocation("src/a.py")).toBe(false);
    expect(isAbsoluteHostLocation("a:b")).toBe(false);
  });
});

describe("normalizeWindowsPath", () => {
  it("uses forward slashes and keeps a UNC prefix as //", () => {
    expect(normalizeWindowsPath("C:\\repo\\a.py")).toBe("C:/repo/a.py");
    expect(normalizeWindowsPath("\\\\server\\share\\f.txt")).toBe("//server/share/f.txt");
  });

  it("leaves other text alone", () => {
    expect(normalizeWindowsPath("src\\a.py")).toBe("src\\a.py");
    expect(normalizeWindowsPath("/a/b")).toBe("/a/b");
  });
});

describe("relativeToWindowsRoot", () => {
  it("strips the root, ignoring case and slash style", () => {
    expect(relativeToWindowsRoot("C:\\Repo\\src\\a.py", "c:/repo/")).toBe("src/a.py");
  });

  it("returns an empty string for the root itself and null outside it", () => {
    expect(relativeToWindowsRoot("C:/repo", "C:\\repo")).toBe("");
    expect(relativeToWindowsRoot("C:/repo2/a.py", "C:\\repo")).toBeNull();
    expect(relativeToWindowsRoot("D:/repo/a.py", "C:\\repo")).toBeNull();
  });
});

describe("resolveWindowsChatPath", () => {
  it("makes a path under the workspace root workspace-relative", () => {
    expect(resolveWindowsChatPath("C:\\repo\\src\\app.py", "C:\\repo")).toEqual({
      path: "src/app.py",
      trusted: true,
    });
  });

  it("keeps a path outside a Windows root host-absolute", () => {
    expect(resolveWindowsChatPath("D:\\x\\y.txt", "C:\\repo")).toEqual({
      path: "D:/x/y.txt",
      trusted: true,
    });
    // On a POSIX workspace a drive path is only a file name.
    expect(resolveWindowsChatPath("C:/x/y.txt", "/home/u/ws")).toBeNull();
  });

  it("resolves nothing while the root is unknown, for the root itself, or with traversal", () => {
    expect(resolveWindowsChatPath("C:\\repo\\a.py", null)).toBeNull();
    expect(resolveWindowsChatPath("C:\\repo", "C:\\repo")).toBeNull();
    expect(resolveWindowsChatPath("C:\\repo\\..\\x.py", "C:\\repo")).toBeNull();
    expect(resolveWindowsChatPath("C:\\a\\..\\x.py", "C:\\repo")).toBeNull();
    expect(resolveWindowsChatPath("C:\\a\\\\x.py", "C:\\repo")).toBeNull();
  });
});

describe("isWindowsDriveRoot", () => {
  it.each([
    ["C:/", true],
    ["c:/", true],
    ["C:", false],
    ["C:/repo", false],
    ["/", false],
  ])("reports %j as %j", (location, expected) => {
    expect(isWindowsDriveRoot(location)).toBe(expected);
  });
});

describe("joinBrowseLocation with Windows locations", () => {
  it("joins under a drive root without doubling the slash", () => {
    expect(joinBrowseLocation("C:/", "repo")).toBe("C:/repo");
    expect(joinBrowseLocation("C:/repo", "src")).toBe("C:/repo/src");
    expect(joinBrowseLocation("/", "etc")).toBe("/etc");
  });
});

describe("windowsParentLocation", () => {
  it("returns the parent directory and keeps a drive root as C:/", () => {
    expect(windowsParentLocation("C:/repo/src/app.py")).toBe("C:/repo/src");
    expect(windowsParentLocation("C:/app.py")).toBe("C:/");
  });
});

describe("resolveChatFilePath with Windows paths", () => {
  it("resolves drive paths in both slash styles", () => {
    expect(resolveChatFilePath("C:\\repo\\src\\app.py", "C:\\repo", null)?.path).toBe("src/app.py");
    expect(resolveChatFilePath("C:/repo/src/app.py", "C:\\repo", null)?.path).toBe("src/app.py");
  });

  it("resolves a UNC path outside the workspace as host-absolute", () => {
    expect(resolveChatFilePath("\\\\server\\share\\file.txt", "C:\\repo", null)).toEqual({
      path: "//server/share/file.txt",
      trusted: true,
    });
  });

  it("supports spaces inside segments", () => {
    expect(resolveChatFilePath("C:\\repo\\Design Notes\\a b.md", "C:\\repo", null)?.path).toBe(
      "Design Notes/a b.md",
    );
  });

  it("still resolves POSIX paths", () => {
    expect(resolveChatFilePath("/home/u/ws/a.py", "/home/u/ws", null)?.path).toBe("a.py");
    expect(resolveChatFilePath("/etc/hosts", "/home/u/ws", null)?.path).toBe("/etc/hosts");
  });

  it("does not link URLs, a:b, or backslash-relative text", () => {
    expect(resolveChatFilePath("https://example.com/a", "C:\\repo", null)).toBeNull();
    expect(resolveChatFilePath("c://host/x", "C:\\repo", null)).toBeNull();
    expect(resolveChatFilePath("a:b", "C:\\repo", null)).toBeNull();
    expect(resolveChatFilePath("src\\app.py", "C:\\repo", null)).toBeNull();
  });
});

describe("path gates", () => {
  it("routes Windows absolute paths away from the relative-path heuristic", () => {
    expect(looksLikeWorkspaceFilePath("C:/repo/a.py")).toBe(false);
    expect(looksLikeWorkspaceFilePath("src/a.py")).toBe(true);
  });

  it("browses drive and UNC paths from the host", () => {
    expect(browseLocationBase("C:/repo")).toBe("host");
    expect(browseLocationBase("/etc")).toBe("host");
    expect(browseLocationBase("src")).toBeNull();
  });

  it("splits a cited line off a drive path", () => {
    expect(splitWorkspaceFileCitation("C:\\repo\\a.py:12")).toMatchObject({
      path: "C:\\repo\\a.py",
      line: 12,
    });
  });
});

describe("rewriteFileUriLinks with Windows file URIs", () => {
  function rewrite(href: string): string {
    const node = { type: "element", tagName: "a", properties: { href } };
    rewriteFileUriLinks()({ tagName: "root", children: [node] } as never);
    return node.properties.href;
  }

  it("turns file:///C:/x into the drive path", () => {
    expect(rewrite("file:///C:/repo/src/app.py")).toBe("C:/repo/src/app.py");
  });

  it("keeps a POSIX file URI as its path", () => {
    expect(rewrite("file:///home/u/a.py")).toBe("/home/u/a.py");
  });
});

describe("windowsDriveSpelling", () => {
  it("keeps the case of a drive path and uses forward slashes", () => {
    expect(windowsDriveSpelling("C:\\Users\\Alice\\Repo-worktrees\\Fix\\")).toBe(
      "C:/Users/Alice/Repo-worktrees/Fix",
    );
    expect(windowsDriveSpelling("D:\\")).toBe("D:/");
  });

  it("returns null for paths that are not drive paths", () => {
    expect(windowsDriveSpelling("/Users/Alice/Repo/")).toBeNull();
    expect(windowsDriveSpelling("  ")).toBeNull();
  });
});
