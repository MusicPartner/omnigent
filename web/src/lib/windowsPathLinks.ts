/**
 * Windows file paths in agent output (`C:\repo\a.py`, `C:/repo/a.py`,
 * `\\server\share\a.txt`) as chat links.
 *
 * Fork-owned leaf: the upstream path-link code calls these instead of testing
 * `startsWith("/")`, so POSIX behaviour stays in the upstream branches.
 */

// `C:\x` or `C:/x`, but not `C://host` (a one-letter URL scheme) or `a:b`.
const DRIVE_PATH = /^[A-Za-z]:(?:\\|\/(?!\/))[^\\/]/;
// `\\server\share\x`; the server and share names have no separator.
const UNC_PATH = /^\\\\[^\\/\s]+\\[^\\/]/;

/** True for a Windows drive path (either slash style) or a backslash UNC path. */
export function isWindowsAbsolutePath(text: string): boolean {
  return DRIVE_PATH.test(text) || UNC_PATH.test(text);
}

/** True for a POSIX absolute path or a Windows drive/UNC path. */
export function isAbsoluteHostLocation(text: string): boolean {
  return text.startsWith("/") || isWindowsAbsolutePath(text);
}

/**
 * The form a Windows path travels in: forward slashes, a UNC prefix as `//`.
 * Anything that is not a Windows absolute path comes back unchanged.
 */
export function normalizeWindowsPath(text: string): string {
  return isWindowsAbsolutePath(text) ? text.replace(/\\/g, "/") : text;
}

/**
 * The filesystem-route path segment for a UNC location (`//server/share/f`), or
 * null for any other location. The leading slashes travel as encoded
 * backslashes: a literal `//` is merged by proxies, and dropping the first slash
 * would read as a POSIX path.
 */
export function uncBrowseSegment(location: string): string | null {
  if (!/^\/\/[^/]+\/[^/]/.test(location)) return null;
  return `%5C%5C${location.slice(2).split("/").map(encodeURIComponent).join("/")}`;
}

/**
 * `path` relative to `root` when it lies under it (drive letters and case
 * ignored as Windows does), `""` for the root itself, or null when outside.
 */
export function relativeToWindowsRoot(path: string, root: string): string | null {
  const p = normalizeWindowsPath(path);
  const r = normalizeWindowsPath(root).replace(/\/+$/, "");
  if (p.toLowerCase() === r.toLowerCase()) return "";
  const prefix = `${r}/`.toLowerCase();
  return p.toLowerCase().startsWith(prefix) ? p.slice(prefix.length) : null;
}

/**
 * Resolve a cited Windows path against the workspace `root`: workspace-relative
 * when under it, otherwise the normalized host-absolute path. Null when the root
 * is unknown or not a Windows path, the path is the root itself, or a segment is empty or `.`/`..`.
 */
export function resolveWindowsChatPath(
  text: string,
  root: string | null,
): { path: string; trusted: true } | null {
  // On a POSIX workspace `C:\a.ts` is just a file name, so only a Windows root reads drives.
  if (!root || !isWindowsAbsolutePath(root)) return null;
  const path = normalizeWindowsPath(text);
  const rel = relativeToWindowsRoot(path, root);
  if (rel === "") return null;
  const tail = rel ?? path.replace(/^(?:[A-Za-z]:\/|\/\/)/, "");
  if (tail.split("/").some((seg) => seg === "" || seg === "." || seg === "..")) return null;
  return { path: rel ?? path, trusted: true };
}

/** The directory listing that holds `path`, keeping a drive root as `C:/`. */
export function windowsParentLocation(path: string): string {
  const parent = path.slice(0, path.lastIndexOf("/"));
  return /^[A-Za-z]:$/.test(parent) ? `${parent}/` : parent;
}
