/** Windows file paths in agent output as chat links, instead of testing `startsWith("/")`. */

import { isWindowsHostPath, pathInWorktree } from "@/hooks/useHostWorktrees";

// `C:\x` or `C:/x`, but not `C://host` (a one-letter URL scheme) or `a:b`.
const DRIVE_PATH = /^[A-Za-z]:(?:\\|\/(?!\/))[^\\/]/;
// `\\server\share\x`; the server and share names have no separator.
const UNC_PATH = /^\\\\[^\\/\s]+\\[^\\/]/;

/** True for a Windows drive path (either slash style) or a backslash UNC path. */
export function isWindowsAbsolutePath(text: string): boolean {
  return DRIVE_PATH.test(text) || UNC_PATH.test(text);
}

/** Forward slashes, with a UNC prefix as `//`. Non-Windows-absolute paths come back unchanged. */
export function normalizeWindowsPath(text: string): string {
  return isWindowsAbsolutePath(text) ? text.replace(/\\/g, "/") : text;
}

/** UNC route segment (`//server/share/f`) with encoded backslashes, since proxies merge `//`. */
export function uncBrowseSegment(location: string): string | null {
  if (!/^\/\/[^/]+\/[^/]/.test(location)) return null;
  return `%5C%5C${location.slice(2).split("/").map(encodeURIComponent).join("/")}`;
}

/** Resolves a cited Windows path against workspace `root`; null if unknown or `.`/`..` appear. */
export function resolveWindowsChatPath(
  text: string,
  root: string | null,
): { path: string; trusted: true } | null {
  // On a POSIX workspace `C:\a.ts` is just a file name, so only a Windows root reads drives.
  if (!root || !isWindowsHostPath(root)) return null;
  const path = normalizeWindowsPath(text);
  // Checked on the whole path: `pathInWorktree` would drop the empty segments of `src\`.
  const segments = path.replace(/^(?:[A-Za-z]:\/|\/\/)/, "").split("/");
  if (segments.some((seg) => seg === "" || seg === "." || seg === "..")) return null;
  const rel = pathInWorktree(root, path);
  if (rel === "") return null;
  return { path: rel ?? path, trusted: true };
}

/** A directory to list, with the drive root `C:` (the parent of `C:/a.ts`) as `C:/`. */
export function windowsListingLocation(directory: string): string {
  return /^[A-Za-z]:$/.test(directory) ? `${directory}/` : directory;
}

/** Comparison key for a Windows drive path: lowercase, forward slashes, no trailing slash. Null otherwise. */
export function windowsDriveWorkspaceKey(path: string): string | null {
  if (!/^[A-Za-z]:[\\/]/.test(path)) return null;
  const normalized = path.replace(/\\/g, "/").replace(/\/+$/, "");
  return (normalized.endsWith(":") ? `${normalized}/` : normalized).toLowerCase();
}

/** Last name in a path that may use either separator; undefined for an empty path. */
export function pathBasename(path: string): string | undefined {
  return path.split(/[\\/]/).filter(Boolean).pop();
}

/**
 * Forward-slash form of a Windows drive path that keeps its letter case, so a path can be
 * submitted in the spelling its owner used. Null for any other path.
 */
export function windowsDriveSpelling(path: string): string | null {
  const trimmed = path.trim();
  if (!/^[A-Za-z]:[\\/]/.test(trimmed)) return null;
  const forward = trimmed.replace(/\\/g, "/").replace(/\/+$/, "");
  return forward.endsWith(":") ? `${forward}/` : forward;
}

/** Where the last name of a path starts, less one; only a Windows path also ends a name at `\`. */
export function lastSeparatorIndex(path: string): number {
  const slash = path.lastIndexOf("/");
  return isWindowsAbsolutePath(path) ? Math.max(slash, path.lastIndexOf("\\")) : slash;
}

/**
 * The drive path that `file:///C:/x` names, still percent-encoded and with a line position that
 * *isCitation* accepts; null for one with another fragment. Undefined when *decodedPath*, the
 * decoded path of *url*, is no drive path.
 */
export function drivePathOfFileUrl(
  url: URL,
  decodedPath: string,
  isCitation: (text: string) => boolean,
): string | null | undefined {
  const decoded = decodedPath.slice(1);
  if (!decodedPath.startsWith("/") || !isWindowsAbsolutePath(decoded) || /[?#]/.test(decodedPath)) {
    return undefined;
  }
  const drive = url.pathname.slice(1);
  if (!url.hash) return drive;
  return isCitation(`${decoded}${url.hash}`) ? `${drive}${url.hash}` : null;
}

/**
 * Keeps the drive of an image's Windows path through a sanitizer, which reads `C:` as a URL
 * scheme: `/C:/x.png` for a drive path (also `C:%5Cx`). {@link unshieldDrivePath} restores it.
 */
export function shieldDriveImage(node: {
  tagName?: string;
  properties?: Record<string, unknown>;
}): void {
  const src = node.properties?.src;
  if (node.tagName !== "img" || typeof src !== "string") return;
  const shielded = /^[A-Za-z]:(?:\/(?!\/)|\\|%5C)/i.test(src) ? `/${src}` : src;
  node.properties = { ...node.properties, src: shielded };
}

/** Undoes {@link shieldDriveImage} on a decoded path, with forward slashes. */
export function unshieldDrivePath(path: string): string {
  const drivePath = path.slice(1);
  return path.startsWith("/") && isWindowsAbsolutePath(drivePath)
    ? normalizeWindowsPath(drivePath)
    : path;
}
