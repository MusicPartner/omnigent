// How a path goes into a terminal: as one POSIX shell word, the way a native terminal types a
// dropped file, and the form Claude Code and Codex read as a pasted file.

// ASCII characters shells and agents read literally; every other ASCII character gets a backslash.
// `~` and `=` are escaped too: zsh expands `=cmd` at a word's start and `~` under extended_glob.
const LITERAL = /^[A-Za-z0-9_\-.,/:@%+]$/;

// Characters no paste can carry safely: controls (C0, DEL, C1), line and paragraph separators,
// bidi controls, interlinear annotation, invisible default-ignorables (which make the echoed
// command read differently from what runs) and lone surrogates, which no real path holds.
const REFUSED =
  /[\p{Cc}\p{Cs}\p{Zl}\p{Zp}\p{Bidi_Control}\u{FFF9}-\u{FFFB}\p{Default_Ignorable_Code_Point}]/u;

/** Whether `path` holds a character a typed path must never carry. */
export function hasRefusedPathCharacter(path: string): boolean {
  return REFUSED.test(path);
}

/**
 * `path` as one backslash-escaped shell word, or null when it holds a refused character or is
 * empty. Non-ASCII characters stay as they are, unnormalized, so the word still names the file.
 */
export function escapeTerminalPath(path: string): string | null {
  if (path === "" || hasRefusedPathCharacter(path)) return null;
  let word = "";
  for (const character of path) {
    const code = character.codePointAt(0) ?? 0;
    word += code > 0x7f || LITERAL.test(character) ? character : `\\${character}`;
  }
  return word;
}

function joinWords(
  paths: readonly string[],
  toWord: (path: string) => string | null,
): string | null {
  if (paths.length === 0) return null;
  const words = paths.map(toWord);
  if (words.some((word) => word === null)) return null;
  return `${words.join(" ")} `;
}

/** The words for `paths`, space-separated with a trailing space, or null if any can't be typed. */
export function terminalPathsInput(paths: readonly string[]): string | null {
  return joinWords(paths, escapeTerminalPath);
}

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
  return joinWords(paths, (path) =>
    isWindowsAbsolutePath(path) ? windowsTerminalPathWord(path) : escapeTerminalPath(path),
  );
}
