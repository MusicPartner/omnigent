"""On Windows a project's Codex settings count exactly when Codex itself loads them.

The expected answers are those of Codex 0.180.0 (``config/read`` of its app-server).
"""

from __future__ import annotations

import ctypes
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from omnigent._fork import omnigent_server_names, windows_codex
from omnigent.harnesses.codex_native import app_server
from omnigent.mcp_disabled_servers import (
    ServerKey,
    _codex_layer_trusted,
    plan_codex_launch,
    set_disabled,
)
from tests.harnesses.codex_native.app_server._support import _test_app_server

windows_only = pytest.mark.skipif(os.name != "nt", reason="Codex folds letter case on Windows")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = tmp_path / "My Long Project"
    (folder / ".git").mkdir(parents=True)
    (folder / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (folder / ".codex").mkdir()
    (folder / ".codex" / "config.toml").write_text(
        '[mcp_servers.omnigent_x]\ncommand = "x"\n[mcp_servers.notes]\ncommand = "x"\n'
    )
    (tmp_path / "home").mkdir()
    return folder


def _short(path: Path) -> str:
    buffer = ctypes.create_unicode_buffer(1024)
    ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer))
    if buffer.value == str(path):
        pytest.skip("this volume has no short names")
    return buffer.value


def _junction(path: Path) -> str:
    import _winapi

    link = path.with_name("Link")
    if not link.exists():
        _winapi.CreateJunction(str(path), str(link))
    return str(link)


def _drive(path: Path) -> str:
    return str(path)[0].swapcase() + str(path)[1:]


Spelling = Callable[[Path], str]
SPELLINGS: dict[str, Spelling] = {
    "exact": str,
    "lower": lambda path: str(path).lower(),
    "upper": lambda path: str(path).upper(),
    "drive": _drive,
    "slash": Path.as_posix,
    "device": lambda path: f"\\\\?\\{path}",
    "trailing": lambda path: f"{path}\\",
    "short": _short,
    "short-lower": lambda path: _short(path).lower(),
    "junction": _junction,
    "junction-lower": lambda path: _junction(path).lower(),
}


@windows_only
@pytest.mark.parametrize(
    ("saved", "opened", "loaded"),
    [
        ("exact", "exact", True),
        ("lower", "exact", True),
        ("upper", "exact", True),
        ("drive", "exact", True),
        ("exact", "upper", True),
        ("exact", "device", True),
        ("lower", "short", True),
        ("lower", "junction", True),
        ("slash", "exact", False),
        ("device", "exact", False),
        ("device", "device", False),
        ("trailing", "exact", False),
        # A short name or a junction counts only when the session was opened through it.
        ("short", "exact", False),
        ("short-lower", "short", True),
        ("junction", "exact", False),
        ("junction-lower", "junction", True),
    ],
)
def test_the_spellings_of_a_trusted_project(
    project: Path, saved: str, opened: str, loaded: bool
) -> None:
    projects = {SPELLINGS[saved](project): {"trust_level": "trusted"}}

    assert _codex_layer_trusted(projects, Path(SPELLINGS[opened](project))) is loaded


@windows_only
@pytest.mark.parametrize(
    ("trusted", "untrusted", "loaded"),
    [
        # The all lower-case spelling counts first, then the first in sort order.
        ("lower", "exact", True),
        ("exact", "lower", False),
        ("upper", "exact", True),
        ("exact", "upper", False),
    ],
)
def test_one_of_two_spellings_counts(
    project: Path, trusted: str, untrusted: str, loaded: bool
) -> None:
    projects = {
        SPELLINGS[trusted](project): {"trust_level": "trusted"},
        SPELLINGS[untrusted](project): {"trust_level": "untrusted"},
    }

    assert _codex_layer_trusted(projects, project) is loaded


@windows_only
def test_only_ascii_letters_are_folded(tmp_path: Path) -> None:
    folder = tmp_path / "ÖVRIGT"
    folder.mkdir()

    def loaded(name: str) -> bool:
        saved = str(folder.with_name(name)).upper().replace(name.upper(), name)
        return _codex_layer_trusted({saved: {"trust_level": "trusted"}}, folder)

    assert loaded("Övrigt")
    assert not loaded("övrigt")


@windows_only
def test_a_mapped_drive_is_not_the_share_to_codex(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "resolve", lambda _path: Path("//server/share/Project"))
    trusted = {"trust_level": "trusted"}

    assert not _codex_layer_trusted({"\\\\server\\share\\Project": trusted}, Path("Z:/Project"))
    assert _codex_layer_trusted(
        {"\\\\?\\UNC\\server\\share\\project": trusted}, Path("Z:/Project")
    )
    assert _codex_layer_trusted({"z:\\project": trusted}, Path("Z:/Project"))


def _save_trust(project: Path, **levels: str) -> Path:
    home = project.parent / "home"
    (home / "config.toml").write_text(
        "".join(
            f'[projects.{json.dumps(SPELLINGS[spelling](project))}]\ntrust_level = "{level}"\n'
            for spelling, level in levels.items()
        )
    )
    return home


@windows_only
@pytest.mark.parametrize(
    ("levels", "loaded"),
    [
        ({"lower": "trusted"}, True),
        # Codex does not load this project now; the switch is for when it does.
        ({"exact": "trusted", "lower": "untrusted"}, False),
    ],
)
@pytest.mark.asyncio
async def test_a_lookalike_server_is_reported_when_codex_loads_the_project(
    monkeypatch: pytest.MonkeyPatch, project: Path, levels: dict[str, str], loaded: bool
) -> None:
    home = _save_trust(project, **levels)
    monkeypatch.setattr(app_server, "acquire_codex_native_process_owner_lock", lambda: None)
    server = _test_app_server(project.parent, home, project.parent / "bridge", project)
    start = AsyncMock(side_effect=FileNotFoundError)
    monkeypatch.setattr("asyncio.create_subprocess_exec", start)

    launch: list[Callable[[], list[str]]] = []
    token = omnigent_server_names._left_out.set(launch)
    try:
        with pytest.raises(FileNotFoundError):
            await server._spawn_app_server_process("unix:///tmp/codex.sock")
    finally:
        omnigent_server_names._left_out.reset(token)

    assert "mcp_servers.omnigent_x.enabled=false" in start.await_args.args
    assert [left_out() for left_out in launch] == [["omnigent_x"] if loaded else []]


@windows_only
@pytest.mark.parametrize("executor", ["codex", "codex-native"])
def test_a_server_the_person_switched_off_stays_off(project: Path, executor: Any) -> None:
    home = _save_trust(project, lower="trusted")
    set_disabled(ServerKey("codex", "notes"), True)

    plan = plan_codex_launch(
        [], executor=executor, active_harnesses=["codex"], codex_home=home, cwd=project
    )

    assert plan.config_overrides == ("mcp_servers.notes.enabled=false",)


def test_linux_and_macos_keep_upstreams_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    def upstream(*args: object) -> tuple[object, ...]:
        return args

    with monkeypatch.context() as patch:
        patch.setattr(os, "name", "posix")
        reader = windows_codex._layer_trusted(upstream, None)

    # A wrapper of its own: the patch counts as installed on every platform.
    assert reader is not upstream
    assert reader({"/work": {}}, None) == ({"/work": {}}, None)
