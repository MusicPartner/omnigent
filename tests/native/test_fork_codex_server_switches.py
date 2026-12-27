"""A Codex launch that switches a project's MCP server off starts, and the server is off."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from omnigent._fork.codex_server_switches import _in_sdk_session, complete_switches
from omnigent.harnesses.codex_native import app_server
from omnigent.mcp_disabled_servers import (
    ServerKey,
    _codex_cli_overrides,
    plan_codex_launch,
    set_disabled,
)
from tests._helpers.mcp_disabled_servers import isolate_codex_system_layers
from tests.harnesses.codex_native.app_server._support import _test_app_server

COMMAND, URL = 'command = "python"\nargs = ["-V"]\n', 'url = "http://localhost:1/mcp"\n'
OFF = {
    COMMAND: {"enabled": False, "command": "off"},
    URL: {"enabled": False, "url": "http://off.invalid"},
}
# The first name fits a dotted path of Codex, the second does not.
NAMES = ["omnigent_lc", "omnigent_l.c"]


@pytest.fixture
def folders(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    isolate_codex_system_layers(monkeypatch, tmp_path / "etc-codex")
    home, project = tmp_path / "home", tmp_path / "project"
    for folder in (home, project / ".git", project / ".codex", project / "sub"):
        folder.mkdir(parents=True)
    (project / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    return SimpleNamespace(home=home, project=project, outside=tmp_path)


def _define(folder: Path, name: str, server: str, more: str = "") -> None:
    (folder / "config.toml").write_text(f"[mcp_servers.{json.dumps(name)}]\n{server}{more}")


def _trust(project: Path, level: str | None) -> str:
    return f'[projects.{json.dumps(str(project))}]\ntrust_level = "{level}"\n' if level else ""


async def _terminal_overrides(
    monkeypatch: pytest.MonkeyPatch, folders: SimpleNamespace, cwd: Path
) -> list[str]:
    """The ``-c`` values of the app-server that a Codex terminal session starts."""
    monkeypatch.setattr(app_server, "acquire_codex_native_process_owner_lock", lambda: None)
    server = _test_app_server(folders.outside, folders.home, folders.outside / "bridge", cwd)
    server.config_overrides = []
    start = AsyncMock(side_effect=FileNotFoundError)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    with pytest.raises(FileNotFoundError):
        await server._spawn_app_server_process("unix:///tmp/codex.sock")
    return [value for flag, value in pairwise(start.await_args.args) if flag == "-c"]


async def _sdk_overrides(folders: SimpleNamespace, name: str) -> list[str]:
    """The ``-c`` values of a Codex SDK session in which the person switched *name* off."""
    set_disabled(ServerKey("codex", name), True)
    plan = plan_codex_launch(
        [],
        executor="codex",
        active_harnesses=["codex"],
        codex_home=folders.home,
        cwd=folders.project,
    )
    spawn = AsyncMock()
    session = SimpleNamespace(_cwd=str(folders.project), _codex_home_dir=folders.home)
    await _in_sdk_session(spawn, None)(session, plan.config_overrides, {})
    return spawn.await_args.args[1]


def _servers(overrides: list[str]) -> dict[str, Any]:
    return _codex_cli_overrides(overrides, Path("config.toml")).get("mcp_servers", {})


def _real_codex_lists(
    folders: SimpleNamespace, cwd: Path, overrides: list[str]
) -> dict[str, bool]:
    """Which servers the installed Codex sees in *cwd*, and whether each is on."""
    codex = shutil.which("codex")
    if codex is None:
        pytest.skip("Codex CLI not installed")
    flags = [part for value in overrides for part in ("-c", value)]
    listed = subprocess.run(
        [codex, *flags, "mcp", "list", "--json"],
        env={**os.environ, "CODEX_HOME": str(folders.home)},
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert listed.returncode == 0, listed.stderr
    return {row["name"]: row["enabled"] for row in json.loads(listed.stdout)}


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("server", [COMMAND, URL], ids=["command", "url"])
@pytest.mark.parametrize("trust", ["trusted", "untrusted", None])
@pytest.mark.parametrize("below", [False, True], ids=["project", "subfolder"])
@pytest.mark.asyncio
async def test_a_terminal_starts_and_the_server_is_off_whatever_codex_trusts(
    monkeypatch: pytest.MonkeyPatch,
    folders: SimpleNamespace,
    name: str,
    server: str,
    trust: str | None,
    below: bool,
) -> None:
    _define(folders.project / ".codex", name, server)
    (folders.home / "config.toml").write_text(_trust(folders.project, trust))
    cwd = folders.project / "sub" if below else folders.project

    overrides = await _terminal_overrides(monkeypatch, folders, cwd)

    assert _servers(overrides) == {name: OFF[server]}


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("server", [COMMAND, URL], ids=["command", "url"])
@pytest.mark.asyncio
async def test_an_sdk_session_keeps_the_persons_own_switch_valid(
    folders: SimpleNamespace, name: str, server: str
) -> None:
    _define(folders.project / ".codex", name, server)
    (folders.home / "config.toml").write_text(_trust(folders.project, "trusted"))

    assert _servers(await _sdk_overrides(folders, name)) == {name: OFF[server]}


@pytest.mark.parametrize("server", [COMMAND, URL], ids=["command", "url"])
@pytest.mark.asyncio
async def test_the_installed_codex_accepts_the_switch(
    monkeypatch: pytest.MonkeyPatch, folders: SimpleNamespace, server: str
) -> None:
    """Outside the project is what Codex sees when it checks a change to its settings."""
    _define(folders.project / ".codex", "omnigent_lc", server)
    config = folders.home / "config.toml"
    for trust in ("untrusted", "trusted"):  # the second: trusted after the start
        config.write_text(_trust(folders.project, trust))
        if trust == "untrusted":
            overrides = await _terminal_overrides(monkeypatch, folders, folders.project)
            monkeypatch.undo()
        for cwd in (folders.project, folders.outside):
            assert _real_codex_lists(folders, cwd, overrides) == {"omnigent_lc": False}


def test_a_server_that_codex_always_reads_keeps_the_plain_switch(folders: SimpleNamespace) -> None:
    """Its own entry says how it is reached; the project's may be of the other kind."""
    _define(folders.home, "notes", URL)
    _define(folders.project / ".codex", "notes", COMMAND)
    switch = ["mcp_servers.notes.enabled=false"]

    assert complete_switches(switch, folders.home, folders.project) == switch
    given = ["mcp_servers.other.enabled=false", 'mcp_servers.other.command="mine"']
    assert complete_switches(given, folders.home, folders.project) == given
