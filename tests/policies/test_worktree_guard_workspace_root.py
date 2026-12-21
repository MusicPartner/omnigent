"""``worktree_guard`` allows an absolute write path only inside the session's workspace."""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from omnigent._fork import patches
from omnigent.policies import session_workspace
from omnigent.policies.builtins.orchestration import worktree_guard
from omnigent.server import windows_host_shell

patches.install()

_SESSION = "conv_workspace"
# Roots that exist on no test machine, so they are compared lexically on every platform.
_WINDOWS_ROOT = "Q:\\ws\\repo"
_POSIX_ROOT = "/nonexistent-ws/repo"


@pytest.fixture(autouse=True)
def recorded_roots(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_workspace, "_roots", {})


def _verdict(root: str | None, tool: str = "Write", **arguments: str) -> str:
    session_workspace.record(_SESSION, root)
    event: dict[str, Any] = {  # type: ignore[explicit-any]
        "type": "tool_call",
        "data": {"name": tool, "arguments": arguments},
        "context": {"conversation_id": _SESSION},
    }
    verdict = worktree_guard()(event, {})
    return "ALLOW" if verdict is None else verdict["result"]


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("Q:\\ws\\repo\\out.txt", "ALLOW"),
        ("out.txt", "ALLOW"),
        ("sub\\out.txt", "ALLOW"),
        ("q:/WS/Repo/sub\\out.txt", "ALLOW"),
        ("\\\\?\\Q:\\ws\\repo\\out.txt", "ALLOW"),
        ("Q:\\ws\\repo\\sub\\..\\out.txt", "ALLOW"),
        ("Q:\\outside\\out.txt", "DENY"),
        ("Q:\\ws\\repo\\..\\out.txt", "DENY"),
        ("Q:\\ws\\repo\\sub\\..\\..\\..\\out.txt", "DENY"),
        ("Q:/ws/repo/../../out.txt", "DENY"),
        # Windows drops the trailing space, which makes this a parent segment.
        ("Q:\\ws\\repo\\.. \\out.txt", "DENY"),
        ("Q:\\ws\\repo-other\\out.txt", "DENY"),
        ("R:\\ws\\repo\\out.txt", "DENY"),
        ("Q:ws\\repo\\out.txt", "DENY"),
        ("\\ws\\repo\\out.txt", "DENY"),
        ("\\\\.\\Q:\\ws\\repo\\out.txt", "DENY"),
        ("\\\\server\\share\\ws\\repo\\out.txt", "DENY"),
        ("/ws/repo/out.txt", "DENY"),
        ("..\\out.txt", "DENY"),
    ],
)
def test_windows_workspace(path: str, expected: str) -> None:
    for tool, key in (("Write", "file_path"), ("Edit", "file_path"), ("sys_os_write", "path")):
        assert _verdict(_WINDOWS_ROOT, tool, **{key: path}) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/nonexistent-ws/repo/out.txt", "ALLOW"),
        ("/nonexistent-ws/repo/sub/../out.txt", "ALLOW"),
        ("out.txt", "ALLOW"),
        ("/nonexistent-ws/repo/../out.txt", "DENY"),
        ("/nonexistent-ws/repository/out.txt", "DENY"),
        ("/nonexistent-ws/Repo/out.txt", "DENY"),
        ("/etc/passwd", "DENY"),
        ("Q:\\ws\\repo\\out.txt", "DENY"),
    ],
)
def test_posix_workspace(path: str, expected: str) -> None:
    assert _verdict(_POSIX_ROOT, file_path=path) == expected


def test_unc_workspace() -> None:
    root = "\\\\server\\share\\repo"
    assert _verdict(root, file_path="\\\\SERVER\\share\\repo\\out.txt") == "ALLOW"
    assert _verdict(root, file_path="\\\\?\\UNC\\server\\share\\repo\\out.txt") == "ALLOW"
    assert _verdict(root, file_path="\\\\server\\other\\repo\\out.txt") == "DENY"


def test_a_session_without_a_recorded_workspace_denies_absolute_paths() -> None:
    assert _verdict(None, file_path="Q:\\ws\\repo\\out.txt") == "DENY"
    assert _verdict(None, file_path="/nonexistent-ws/repo/out.txt") == "DENY"
    assert _verdict(None, file_path="out.txt") == "ALLOW"
    session_workspace.record("conv_other", _WINDOWS_ROOT)
    event = {
        "type": "tool_call",
        "data": {"name": "Write", "arguments": {"file_path": "Q:\\ws\\repo\\out.txt"}},
    }
    assert worktree_guard()(event, {})["result"] == "DENY"


def test_an_outside_path_beside_an_inside_path_is_denied() -> None:
    inside, outside = "Q:\\ws\\repo\\a.ipynb", "Q:\\outside\\a.ipynb"
    assert _verdict(_WINDOWS_ROOT, "NotebookEdit", path=inside, notebook_path=outside) == "DENY"
    assert _verdict(_WINDOWS_ROOT, "NotebookEdit", path=inside, notebook_path=inside) == "ALLOW"


def _link_directory(link: Path, target: Path) -> None:
    """Create a directory link without Developer Mode: a junction on Windows."""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    (root / "sub").mkdir(parents=True)
    (tmp_path / "outside").mkdir()
    return root


def test_existing_workspace_allows_inside_and_denies_outside(workspace: Path) -> None:
    root = str(workspace)
    mixed = str(workspace / "sub" / "new.txt").replace("\\", "/")
    assert _verdict(root, file_path=str(workspace / "new.txt")) == "ALLOW"
    assert _verdict(root, file_path=mixed) == "ALLOW"
    assert _verdict(root, file_path=str(workspace / "sub" / ".." / ".." / "x.txt")) == "DENY"
    assert _verdict(root, file_path=str(workspace.parent / "outside" / "x.txt")) == "DENY"
    assert _verdict(root, file_path="new.txt") == "ALLOW"


@pytest.mark.skipif(sys.platform != "win32", reason="paths are case-insensitive on Windows")
def test_existing_workspace_ignores_drive_and_name_case(workspace: Path) -> None:
    path = str(workspace / "sub" / "new.txt")
    assert _verdict(str(workspace), file_path=path.swapcase()) == "ALLOW"
    assert _verdict(str(workspace), file_path="\\\\?\\" + path) == "ALLOW"


def test_a_link_inside_the_workspace_that_leaves_it_is_denied(workspace: Path) -> None:
    _link_directory(workspace / "escape", workspace.parent / "outside")
    root = str(workspace)
    assert _verdict(root, file_path=str(workspace / "escape" / "x.txt")) == "DENY"
    assert _verdict(root, file_path=str(workspace / "escape" / "new" / "x.txt")) == "DENY"


def test_a_link_outside_the_workspace_that_enters_it_is_allowed(workspace: Path) -> None:
    _link_directory(workspace.parent / "entry", workspace / "sub")
    assert _verdict(str(workspace), file_path=str(workspace.parent / "entry" / "x.txt")) == "ALLOW"


def _short_name(path: Path) -> str:
    import ctypes

    buffer = ctypes.create_unicode_buffer(1024)
    length = ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer))
    return buffer.value if 0 < length < len(buffer) else str(path)


@pytest.mark.skipif(sys.platform != "win32", reason="8.3 short names exist only on Windows")
def test_a_short_name_resolves_to_its_long_path(workspace: Path) -> None:
    inside = workspace / "a long directory name"
    outside = workspace.parent / "outside" / "another long directory"
    inside.mkdir()
    outside.mkdir()
    short_inside, short_outside = _short_name(inside), _short_name(outside)
    if os.path.normcase(short_inside) == os.path.normcase(str(inside)):
        pytest.skip("this volume does not generate 8.3 short names")
    assert _verdict(str(workspace), file_path=short_inside + "\\x.txt") == "ALLOW"
    assert _verdict(str(workspace), file_path=short_outside + "\\x.txt") == "DENY"


@pytest.mark.parametrize(
    ("root", "path", "expected"),
    [
        (_WINDOWS_ROOT, "Q:\\ws\\repo\\src\\a.py", "src/a.py"),
        (_WINDOWS_ROOT, "q:/ws/repo/", "."),
        (_WINDOWS_ROOT, "src\\a.py", None),
        (_WINDOWS_ROOT, "Q:\\ws\\repo\\a\x00.py", None),
        (_WINDOWS_ROOT, "Q:\\ws", None),
        (_POSIX_ROOT, "/nonexistent-ws/repo/src/a.py", "src/a.py"),
        (_POSIX_ROOT, "src/a.py", None),
    ],
)
def test_relative_path_inside(root: str, path: str, expected: str | None) -> None:
    assert session_workspace.relative_path_inside(root, path) == expected


def test_record_forgets_and_evicts_the_oldest_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_workspace, "_MAX_SESSIONS", 2)
    for name in ("conv_a", "conv_b", "conv_c"):
        session_workspace.record(name, f"/ws/{name}")
    session_workspace.record("conv_c", None)
    assert session_workspace._roots == {"conv_b": "/ws/conv_b"}
    assert session_workspace.workspace_root({"context": {"conversation_id": "conv_b"}})
    assert session_workspace.workspace_root({"context": {"conversation_id": "conv_c"}}) is None
    assert session_workspace.workspace_root({}) is None


class _Store:
    def __init__(self, conversation: object | None) -> None:
        self._conversation = conversation

    def get_conversation(self, conversation_id: str) -> object:
        if self._conversation is None:
            raise RuntimeError("store unavailable")
        return self._conversation


@pytest.mark.parametrize(
    ("conversation", "stored", "expected"),
    [
        (types.SimpleNamespace(workspace=_WINDOWS_ROOT), None, {_SESSION: _WINDOWS_ROOT}),
        (None, types.SimpleNamespace(workspace=_POSIX_ROOT), {_SESSION: _POSIX_ROOT}),
        (types.SimpleNamespace(workspace=None), None, {}),
        (None, None, {}),
    ],
)
def test_server_records_the_workspace_when_it_builds_the_policy_engine(
    conversation: object | None, stored: object | None, expected: dict[str, str]
) -> None:
    session_workspace.record(_SESSION, "/stale")
    build = windows_host_shell.wrap_build_policy_engine(lambda **kwargs: "engine")

    engine = build(
        spec=types.SimpleNamespace(os_env=None),
        conversation_id=_SESSION,
        conversation_store=_Store(stored),
        conversation=conversation,
    )

    assert engine == "engine"
    assert session_workspace._roots == expected


@pytest.mark.parametrize(
    ("tool", "arguments", "expected"),
    [
        ("apply_patch", {"input": "*** Add File: Q:\\ws\\repo\\out.txt\n+x\n"}, "ALLOW"),
        ("apply_patch", {"input": "*** Add File: Q:\\outside\\out.txt\n+x\n"}, "DENY"),
        ("powershell", {"command": "Set-Content -Path Q:\\ws\\repo\\out.txt -Value x"}, "ALLOW"),
        ("powershell", {"command": "Set-Content -Path Q:\\outside\\out.txt -Value x"}, "DENY"),
    ],
)
def test_patch_and_shell_writes_use_the_workspace(
    tool: str, arguments: dict[str, str], expected: str
) -> None:
    """A patch or shell write to an absolute path inside the workspace is judged as relative."""
    assert _verdict(_WINDOWS_ROOT, tool, **arguments) == expected


def test_acp_string_raw_input_is_patch_text() -> None:
    """An ACP agent that sends a bare patch string keeps it as ``input`` for the policies."""
    from omnigent.inner.tool_event_wrappers import patch_text_call

    params = {"toolCall": {"title": "apply_patch", "rawInput": "*** Begin Patch"}}
    assert patch_text_call(params, ("apply_patch", {})) == (
        "apply_patch",
        {"input": "*** Begin Patch"},
    )
    assert patch_text_call(params, ("apply_patch", {"path": "a"})) == (
        "apply_patch",
        {"path": "a"},
    )
    assert patch_text_call({"toolCall": {"rawInput": ""}}, ("x", {})) == ("x", {})


def test_only_ascii_letters_fold_case() -> None:
    """NTFS keeps a non-ASCII look-alike apart: the Kelvin sign is not ``k``."""
    root = "Q:\\work\\repo"
    assert session_workspace.relative_path_inside(root, "q:\\WORK\\repo\\a.txt") == "a.txt"
    assert session_workspace.relative_path_inside(root, "Q:\\wor\u212a\\repo\\a.txt") is None
