// A cloned session's Windows paths, kept in the letter case its own session used: Windows
// compares paths without case, but a path is submitted and shown as it was spelled.

import { windowsDriveSpelling, windowsDriveWorkspaceKey } from "@/lib/windowsPathLinks";
import { normalizeWorkspacePath } from "./NewChatDialog";

/** `normalizeWorkspacePath`, but a Windows drive path keeps its letter case. */
export function spelledWorkspacePath(path: string): string | null {
  return windowsDriveSpelling(path) ?? normalizeWorkspacePath(path);
}

/** `path` as one of the source session's own paths spells it, if both name one Windows directory. */
export function inSourceSpelling(path: string, ...sourcePaths: (string | null)[]): string {
  const key = windowsDriveWorkspaceKey(path);
  if (key === null) return path;
  return sourcePaths.find((source) => source && windowsDriveWorkspaceKey(source) === key) ?? path;
}
