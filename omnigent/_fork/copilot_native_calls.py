"""Tell whether native Copilot's question is about a tool call that was already approved.

``permissionRequest`` carries no call id. A command and the arguments of an MCP tool come back as
they were; a file change comes back as a diff, which is applied here and compared.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from omnigent.inner.copilot_tool_hook import _KIND_BY_TOOL, _SHELL_TOOLS

_HUNK = re.compile(r"@@ -(\d+)(?:,\d+)? \+\d+(?:,\d+)? @@")
_PATCHED_FILE = re.compile(r"\*\*\* (Add|Update|Delete) File: (.+)")


def same_request(
    tool: str,
    arguments: dict[str, Any],
    request: Mapping[str, object],
    cwd: str,
) -> bool:
    """Whether the SDK's permission *request* is about *tool* with *arguments*; in doubt not."""
    kind = request.get("kind")
    if kind in ("read", "url"):
        key = "path" if kind == "read" else "url"
        return _KIND_BY_TOOL.get(tool) == kind and arguments.get(key) == request.get(key)
    if kind == "shell":
        asked, given = "shell", {"command": request.get("fullCommandText")}
    elif kind == "write":
        asked, given = "edit", {"file_path": request.get("fileName"), "diff": request.get("diff")}
    elif kind == "mcp":
        asked = f"{request.get('serverName')}/{request.get('toolName')}"
        given = request.get("args") or {}
    else:
        return False
    return same_call(tool, arguments, {"toolName": asked, "toolInput": given, "cwd": cwd})


def same_call(tool: str, arguments: dict[str, Any], question: dict[str, Any]) -> bool:
    """Whether *question*, a ``permissionRequest``, asks about *tool* with *arguments*.

    In doubt it does not, and a person is asked once more.
    """
    asked, given = question.get("toolName"), question.get("toolInput")
    if not isinstance(asked, str) or not isinstance(given, dict):
        return False
    if tool.lower() in _SHELL_TOOLS:
        return (
            asked.lower() in _SHELL_TOOLS
            and "command" in given
            and all(arguments.get(key) == value for key, value in given.items())
        )
    if tool in ("create", "edit", "apply_patch"):
        path, diff, cwd = given.get("file_path"), given.get("diff"), question.get("cwd")
        if not (isinstance(path, str) and isinstance(diff, str) and isinstance(cwd, str)):
            return False
        return asked == "edit" and _same_change(tool, arguments, Path(cwd, path), diff, Path(cwd))
    # The hook before the call joins server and tool with a hyphen, the question with a slash.
    return asked.replace("/", "-", 1) == tool and given == arguments


def _same_change(tool: str, arguments: dict[str, Any], path: Path, diff: str, cwd: Path) -> bool:
    if tool == "apply_patch":
        patch = _lines(str(arguments.get("input", "")))
        files = [match for line in patch if (match := _PATCHED_FILE.fullmatch(line))]
        if len(files) != 1 or files[0][1] == "Delete" or not _same_path(cwd / files[0][2], path):
            return False
        return _changes(patch) == _changes(_hunks(diff))
    target = arguments.get("path")
    if not isinstance(target, str) or not _same_path(cwd / target, path):
        return False
    try:
        before = path.read_bytes().decode("utf-8", errors="replace").replace("\r\n", "\n")
    except FileNotFoundError:
        before = ""
    except OSError:
        return False
    if tool == "create":
        after = arguments.get("file_text", "")
        return isinstance(after, str) and _apply(_hunks(diff), _lines(before)) == _lines(after)
    old, new = (
        str(arguments.get(key, "")).replace("\r\n", "\n") for key in ("old_str", "new_str")
    )
    if before.count(old) != 1:
        return False
    # The diff of an edit shows the empty text after the last newline as a line of its own.
    return _apply(_hunks(diff), before.split("\n")) == before.replace(old, new).split("\n")


def _same_path(one: Path, other: Path) -> bool:
    return os.path.normcase(os.path.abspath(one)) == os.path.normcase(os.path.abspath(other))


def _lines(text: str) -> list[str]:
    lines = text.replace("\r\n", "\n").split("\n")
    # A last line with and without its newline look the same in a diff's lines.
    return lines[:-1] if lines[-1] == "" else lines


def _hunks(diff: str) -> list[str]:
    """Return *diff* from its first hunk on."""
    lines = _lines(diff)
    first = next((index for index, line in enumerate(lines) if _HUNK.match(line)), len(lines))
    return lines[first:]


def _changes(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith(("+", "-"))]


def _apply(hunks: list[str], before: list[str]) -> list[str] | None:
    """Return *before* with *hunks* applied, ``None`` when they do not fit it."""
    after: list[str] = []
    position = 0
    for line in hunks:
        if hunk := _HUNK.match(line):
            start = min(max(int(hunk[1]) - 1, 0), len(before))
            if start < position:
                return None
            after += before[position:start]
            position = start
        elif line.startswith("+"):
            after.append(line[1:])
        elif line.startswith((" ", "-")) or not line:
            if position >= len(before) or before[position] != line[1:]:
                return None
            if not line.startswith("-"):
                after.append(before[position])
            position += 1
        elif not line.startswith("\\"):
            return None
    return after + before[position:]
