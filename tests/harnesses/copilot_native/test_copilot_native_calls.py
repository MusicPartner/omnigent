"""An approval of native Copilot counts for exactly the call it was given for."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnigent._fork.copilot_native_calls import same_call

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
