// How a Windows host's staged file goes into a terminal: as one PowerShell or cmd word.

import {
  escapeTerminalPath,
  hasRefusedPathCharacter,
  terminalPathsInput,
} from "./terminalPathWord";

// A drive path (`C:\` or `C:/`) or a UNC path (`\\server\share`).
const WINDOWS_ABSOLUTE = /^(?:[A-Za-z]:[\\/]|\\\\[^\\/]+\\[^\\/]+)/;
// Typed bare in PowerShell and cmd.
const WINDOWS_LITERAL = /^[A-Za-z0-9_\-.\\/:]*$/;
// PowerShell expands `$` and backticks inside double quotes, cmd expands `%`, and `"` or a
// typographic double quote (which PowerShell also reads as one) would end the quoting.
const WINDOWS_REFUSED = /[$`%"\u201C-\u201E]/;

/** Whether `path` is an absolute Windows path: a drive path or a UNC path. */
export function isWindowsAbsolutePath(path: string): boolean {
  return WINDOWS_ABSOLUTE.test(path);
}

/**
 * `path` as one word for PowerShell or cmd: bare when every character is literal, else in double
 * quotes; null when it holds a character either shell would expand or that would end the quotes.
 */
export function windowsTerminalPathWord(path: string): string | null {
  if (path === "" || hasRefusedPathCharacter(path) || WINDOWS_REFUSED.test(path)) return null;
  return WINDOWS_LITERAL.test(path) ? path : `"${path}"`;
}

/**
 * Like `terminalPathsInput` for paths a host staged, which may be Windows paths: each is typed in
 * the form its own shape calls for, whatever OS the browser runs on.
 */
export function terminalStagedPathsInput(paths: readonly string[]): string | null {
  return terminalPathsInput(paths, (path) =>
    isWindowsAbsolutePath(path) ? windowsTerminalPathWord(path) : escapeTerminalPath(path),
  );
}
