"""An approval of native Copilot counts for exactly the call it was given for."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnigent._fork.copilot_native_calls import same_call
from omnigent._platform import IS_WINDOWS

_HEAD = "\ndiff --git a/f.txt b/f.txt\nindex 1..2 100644\n--- a/f.txt\n+++ b/f.txt\n"
_BEFORE = "one\ntwo\nthree\nfour\nfive\nsix\n"
_EDIT = {"path": "f.txt", "old_str": "wo\nthr", "new_str": "WO\nnew\nTHR"}
_EDITED = "@@ -1,6 +1,7 @@\n one\n-two\n-three\n+tWO\n+new\n+THRee\n four\n five\n six\n"
_PATCH = "*** Begin Patch\n*** Update File: f.txt\n@@\n-two\n+TWO\n*** End Patch\n"
_PATCHED = "@@ -1,3 +1,3 @@\n one\n-two\n+TWO\n three\n"


def _question(tool: str, given: object, cwd: Path) -> dict[str, Any]:
    return {"toolName": tool, "toolInput": given, "cwd": str(cwd)}


@pytest.mark.parametrize(
    ("tool", "arguments", "diff", "same"),
    [
        pytest.param("edit", _EDIT, _EDITED, True, id="edit"),
        pytest.param("edit", _EDIT, _EDITED.replace("\n", "\r\n"), True, id="edit-crlf-diff"),
        pytest.param("edit", _EDIT, _EDITED.replace("+new", "+evil"), False, id="other-text"),
        pytest.param(
            "edit", _EDIT, _EDITED.replace("+tWO\n+new", "+new\n+tWO"), False, id="other-order"
        ),
        pytest.param("edit", _EDIT, _EDITED + "@@ -6,1 +7,2 @@\n six\n+x\n", False, id="more"),
        pytest.param("edit", _EDIT, "", False, id="no-diff"),
        pytest.param("edit", {**_EDIT, "old_str": "e"}, _EDITED, False, id="ambiguous-edit"),
        pytest.param("edit", {**_EDIT, "path": "g.txt"}, _EDITED, False, id="other-file"),
        pytest.param(
            "create",
            {"path": "f.txt", "file_text": "one\n"},
            "@@ -1,6 +1,1 @@\n one\n-two\n-three\n-four\n-five\n-six\n",
            True,
            id="create-over-a-file",
        ),
        pytest.param("apply_patch", {"input": _PATCH}, _PATCHED, True, id="patch"),
        pytest.param(
            "apply_patch", {"input": _PATCH}, _PATCHED.replace("+T", "+X"), False, id="other-patch"
        ),
        pytest.param(
            "apply_patch",
            {"input": _PATCH.replace("*** End", "*** Add File: g.txt\n*** End")},
            _PATCHED,
            False,
            id="patch-of-two-files",
        ),
    ],
)
def test_a_file_change(
    tmp_path: Path, tool: str, arguments: dict[str, Any], diff: str, same: bool
) -> None:
    file = tmp_path / "f.txt"
    file.write_text(_BEFORE, encoding="utf-8", newline="\r\n")
    question = _question("edit", {"file_path": str(file), "diff": _HEAD + diff}, tmp_path)
    assert same_call(tool, arguments, question) is same


@pytest.mark.parametrize(
    ("exists", "same"), [(True, IS_WINDOWS), (False, False)], ids=["one-file", "unknown"]
)
def test_a_file_under_another_spelling(tmp_path: Path, exists: bool, same: bool) -> None:
    """Where the folder is case sensitive, the other spelling is another file."""
    if exists:
        (tmp_path / "new.txt").touch()
    given = {"file_path": str(tmp_path / "NEW.txt"), "diff": "@@ -0,0 +1,1 @@\n+one\n"}
    call = {"path": "new.txt", "file_text": "one\n"}
    assert same_call("create", call, _question("edit", given, tmp_path)) is same


_LONG = "".join(f"line {number}\n" for number in range(60))
_LONG_EDIT = {"old_str": "line 30\nline 31", "new_str": "new\nold\nmore"}
_LONG_DIFF = (
    "@@ -28,8 +28,9 @@\n line 27\n line 28\n line 29\n-line 30\n-line 31\n"
    "+new\n+old\n+more\n line 32\n line 33\n line 34\n"
)
_ONE_LINE = {"old_str": "hello", "new_str": "hullo"}


@pytest.mark.parametrize(
    ("before", "change", "diff"),
    [
        pytest.param(
            "x\ny\n",
            {"old_str": "x", "new_str": "zz"},
            "@@ -1,3 +1,3 @@\n-x\n+zz\n y\n \n",
            id="lf",
        ),
        pytest.param(
            "x\r\ny\r\n",
            {"old_str": "x", "new_str": "zz"},
            "@@ -1,3 +1,3 @@\n-x\n+zz\n y\n \n",
            id="crlf",
        ),
        pytest.param("hello\n", _ONE_LINE, "@@ -1,2 +1,2 @@\n-hello\n+hullo\n \n", id="one-line"),
        pytest.param(
            "hello\r\n", _ONE_LINE, "@@ -1,2 +1,2 @@\n-hello\n+hullo\n \n", id="one-line-crlf"
        ),
        pytest.param("hello", _ONE_LINE, "@@ -1,1 +1,1 @@\n-hello\n+hullo\n", id="no-newline"),
        pytest.param(_LONG, _LONG_EDIT, _LONG_DIFF, id="far-from-the-end"),
        pytest.param(
            _LONG.replace("\n", "\r\n"), _LONG_EDIT, _LONG_DIFF, id="far-from-the-end-crlf"
        ),
        pytest.param(
            "Å 日本\nb\n",
            {"old_str": "b", "new_str": "ö"},
            "@@ -1,3 +1,3 @@\n Å 日本\n-b\n+ö\n \n",
            id="non-ascii",
        ),
        pytest.param(
            "a\nb\nc\n",
            {"old_str": "b\n", "new_str": ""},
            "@@ -1,4 +1,3 @@\n a\n-b\n c\n \n",
            id="deleted-line",
        ),
    ],
)
def test_an_edit_matches_wherever_it_is_in_the_file(
    tmp_path: Path, before: str, change: dict[str, str], diff: str
) -> None:
    """The diffs are those of Copilot CLI 1.0.129."""
    file = tmp_path / "f.txt"
    file.write_bytes(before.encode())
    question = _question("edit", {"file_path": str(file), "diff": _HEAD + diff}, tmp_path)
    assert same_call("edit", {"path": str(file), **change}, question)
    other = {**change, "new_str": change["new_str"] + "!"}
    assert not same_call("edit", {"path": str(file), **other}, question)


@pytest.mark.parametrize(
    ("diff", "same"), [("+x\n+y\n", True), ("+x\n", False), ("+y\n+x\n", False)]
)
def test_a_new_file(tmp_path: Path, diff: str, same: bool) -> None:
    arguments = {"path": str(tmp_path / "new.txt"), "file_text": "x\ny"}
    given = {"file_path": "new.txt", "diff": f"{_HEAD}@@ -1,0 +1,2 @@\n{diff}"}
    assert same_call("create", arguments, _question("edit", given, tmp_path)) is same


@pytest.mark.parametrize(
    ("tool", "arguments", "asked", "given", "same"),
    [
        pytest.param("bash", {"command": "a", "x": 1}, "bash", {"command": "a"}, True, id="shell"),
        pytest.param(
            "bash", {"command": "a"}, "bash", {"command": "b"}, False, id="other-command"
        ),
        pytest.param("bash", {"command": "a"}, "bash", {}, False, id="no-command"),
        pytest.param("bash", {"command": "a"}, "srv/x", {"command": "a"}, False, id="other-kind"),
        pytest.param("my-srv-do", {"a": 1}, "my-srv/do", {"a": 1}, True, id="mcp"),
        pytest.param("my-srv-do", {"a": 1}, "my-srv/do", {"a": 2}, False, id="other-arguments"),
        pytest.param("my-srv-do", {"a": 1}, "my-srv/undo", {"a": 1}, False, id="other-tool"),
        pytest.param("my-srv-do", {}, None, {}, False, id="unreadable"),
    ],
)
def test_a_command_or_mcp_tool(
    tmp_path: Path, tool: str, arguments: dict[str, Any], asked: Any, given: object, same: bool
) -> None:
    assert same_call(tool, arguments, _question(asked, given, tmp_path)) is same
