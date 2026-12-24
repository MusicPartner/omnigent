import { describe, expect, it } from "vitest";

import {
  isWindowsAbsolutePath,
  terminalStagedPathsInput,
  windowsTerminalPathWord,
} from "./forkTerminalPathWord";
import { terminalPathsInput } from "./terminalPathWord";
import { stageTerminalFiles } from "./terminalFileStaging";

const STAGED = "C:\\Users\\example\\AppData\\Local\\omnigent-terminal-files\\k1\\d1";

describe("isWindowsAbsolutePath", () => {
  it.each([
    "C:\\Users\\example\\a.png",
    "c:/Users/example/a.png",
    "\\\\server\\share\\a.png",
    "\\\\server\\share",
  ])("accepts %j", (path) => {
    expect(isWindowsAbsolutePath(path)).toBe(true);
  });

  it.each([
    "/tmp/a.png",
    "C:",
    "C:a.png",
    "a.png",
    "\\Users\\a.png",
    "\\\\server",
    "\\\\\\share\\a.png",
    "//server/share/a.png",
    "",
  ])("rejects %j", (path) => {
    expect(isWindowsAbsolutePath(path)).toBe(false);
  });
});

describe("windowsTerminalPathWord", () => {
  it.each([
    ["a plain drive path", `${STAGED}\\photo_1-v2.png`, `${STAGED}\\photo_1-v2.png`],
    ["a forward-slash drive path", "C:/Users/example/a.png", "C:/Users/example/a.png"],
    ["a UNC path", "\\\\server\\share\\dir\\a.png", "\\\\server\\share\\dir\\a.png"],
  ])("types %s unchanged", (_case, path, expected) => {
    expect(windowsTerminalPathWord(path)).toBe(expected);
  });

  it.each([
    ["spaces", `${STAGED}\\my photo.png`, `"${STAGED}\\my photo.png"`],
    [
      "a UNC path with spaces",
      "\\\\server\\share\\My Docs\\a.png",
      '"\\\\server\\share\\My Docs\\a.png"',
    ],
    [
      "shell syntax",
      "C:\\a;b&c|d(e)'f'!g^h#i{j}[k]@l,m+n=o~p<q>r.png",
      "\"C:\\a;b&c|d(e)'f'!g^h#i{j}[k]@l,m+n=o~p<q>r.png\"",
    ],
    ["non-ASCII", "C:\\Users\\caf\u00e9\\日本語.png", '"C:\\Users\\caf\u00e9\\日本語.png"'],
  ])("quotes %s", (_case, path, expected) => {
    expect(windowsTerminalPathWord(path)).toBe(expected);
  });

  it.each([
    ["a dollar sign", "C:\\a$b.png"],
    ["a backtick", "C:\\a`b.png"],
    ["a percent sign", "C:\\a%PATH%b.png"],
    ["a double quote", 'C:\\a"b.png'],
    ["a left typographic double quote", "C:\\a\u201Cb.png"],
    ["a right typographic double quote", "C:\\a\u201Db.png"],
    ["a low typographic double quote", "C:\\a\u201Eb.png"],
    ["a tab", "C:\\a\tb.png"],
    ["a newline", "C:\\a\nb.png"],
    ["an escape", "C:\\a\u001b[201~b.png"],
    ["DEL", "C:\\a\u007fb.png"],
    ["a bidi control", "C:\\a\u202eb.png"],
    ["nothing", ""],
  ])("refuses %s", (_case, path) => {
    expect(windowsTerminalPathWord(path)).toBeNull();
  });
});

// The same words go to every terminal of a Windows host, a shell's or an agent CLI's.
describe("a file dropped on a Windows host's terminal", () => {
  it.each([
    ["a plain name", "shot.png", `${STAGED}\\shot.png `],
    ["spaces", "my shot.png", `"${STAGED}\\my shot.png" `],
    ["an ampersand and an apostrophe", "R&D o'brien.png", `"${STAGED}\\R&D o'brien.png" `],
    ["letters outside ASCII", "räksmörgås.png", `"${STAGED}\\räksmörgås.png" `],
  ])("is typed as one word for %s", async (_case, name, input) => {
    const outcome = await stageTerminalFiles([new File(["x"], name)], {
      send: async (file) => ({ ok: true, path: `${STAGED}\\${file.name}` }),
      signal: new AbortController().signal,
    });

    expect(outcome).toEqual({ kind: "type", input });
  });
});

describe("terminalStagedPathsInput", () => {
  it("types each path in the form its shape calls for", () => {
    expect(
      terminalStagedPathsInput([
        `${STAGED}\\a.png`,
        `${STAGED}\\b b.png`,
        "/staged/c c.png",
        "\\\\server\\share\\d.png",
      ]),
    ).toBe(`${STAGED}\\a.png "${STAGED}\\b b.png" /staged/c\\ c.png \\\\server\\share\\d.png `);
  });

  // POSIX paths keep exactly the words the local-path drop types.
  it.each([
    [["/staged/a.png", "/staged/b b.png"]],
    [["/tmp/a;rm -rf $HOME`id`|x&y", "/tmp/~=~"]],
    [["/tmp/C:\\a.png"]],
    [["relative\\a.png"]],
    [["/tmp/a\u202eb.png"]],
  ])("types POSIX paths %j as terminalPathsInput does", (paths) => {
    expect(terminalStagedPathsInput(paths)).toBe(terminalPathsInput(paths));
  });

  it("types nothing when any path can't be typed", () => {
    expect(terminalStagedPathsInput(["/staged/a.png", "C:\\a$b.png"])).toBeNull();
    expect(terminalStagedPathsInput([])).toBeNull();
  });
});
