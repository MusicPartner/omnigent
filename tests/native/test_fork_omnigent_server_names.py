"""A server whose tools could pass as Omnigent's own stays off, and the person is told."""

from __future__ import annotations

import asyncio
import json
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from omnigent._fork import launch_notes
from omnigent._fork.omnigent_server_names import codex_server_could_offer
from omnigent.harnesses.claude_native import bridge, caller_settings
from omnigent.harnesses.codex_native import app_server
from omnigent.harnesses.codex_native.app_server import CodexNativeAppServer
from omnigent.harnesses.codex_native.bridge import codex_home_for_bridge_dir
from omnigent.mcp_disabled_servers import _codex_cli_overrides
from omnigent.runner import native
from omnigent.runner.native import orchestration
from omnigent.runner.resource_registry import SessionResourceRegistry
from tests._helpers.mcp_disabled_servers import (
    isolate_claude_settings,
    isolate_codex_system_layers,
)
from tests.harnesses.claude_native.test_caller_settings import _instance, validator  # noqa: F401
from tests.harnesses.codex_native.app_server._support import _test_app_server
from tests.runner.helpers import NullServerClient

OWN = ('mcp_servers.omnigent.command="own"',)
FOREIGN = ["omnigent-", "omnigent.", "omnigent_", "omnigent__github", "omnigent_x"]
# "mcp__omnigent_" is one more for Codex, which adds no second "mcp__".
LEFT_OUT = ["mcp__omnigent_", *FOREIGN]
KEPT = ["Omnigent_x", "my_omnigent_", "notes", "omnigent-x", "omnigentx"]


@pytest.fixture
def codex(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CodexNativeAppServer:
    """An app-server in a trusted project whose Codex config brings every server."""
    isolate_codex_system_layers(monkeypatch, tmp_path / "etc-codex")
    home, project = tmp_path / "home", tmp_path / "project"
    home.mkdir()
    (project / ".git").mkdir(parents=True)
    (project / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (project / ".codex").mkdir()
    (home / "config.toml").write_text(
        f'[projects.{json.dumps(str(project))}]\ntrust_level = "trusted"\n'
    )
    (project / ".codex" / "config.toml").write_text(
        "".join(
            f'[mcp_servers.{json.dumps(name)}]\ncommand = "x"\n'
            for name in ("omnigent", *LEFT_OUT, *KEPT)
        )
    )
    monkeypatch.setattr(app_server, "acquire_codex_native_process_owner_lock", lambda: None)
    server = _test_app_server(tmp_path, home, tmp_path / "bridge", project)
    server.config_overrides = list(OWN)
    return server


async def _started_with(
    server: CodexNativeAppServer, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    """The MCP servers on the command line of the process that *server* would start."""
    start = AsyncMock(side_effect=FileNotFoundError)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    with pytest.raises(FileNotFoundError):
        await server._spawn_app_server_process("unix:///tmp/codex.sock")
    argv = start.await_args.args
    overrides = [value for flag, value in pairwise(argv) if flag == "-c"]
    return _codex_cli_overrides(overrides, Path("config.toml"))["mcp_servers"]


@pytest.mark.asyncio
async def test_codex_starts_without_the_servers_that_look_like_omnigents(
    monkeypatch: pytest.MonkeyPatch, codex: CodexNativeAppServer, caplog: pytest.LogCaptureFixture
) -> None:
    config = codex.cwd / ".codex" / "config.toml"
    before = config.read_text()
    off = {"enabled": False, "command": "off"}
    expected = {"omnigent": {"command": "own"}, **dict.fromkeys(LEFT_OUT, off)}

    assert await _started_with(codex, monkeypatch) == expected
    once = codex.config_overrides
    # A second start of the same session.
    assert await _started_with(codex, monkeypatch) == expected
    assert codex.config_overrides == once

    assert config.read_text() == before
    assert "omnigent__github" in caplog.text and "Rename the server" in caplog.text


def test_a_server_counts_after_its_entry_is_taken_out_again(
    codex: CodexNativeAppServer, tmp_path: Path
) -> None:
    """Codex keeps it running."""
    bridge_dir = tmp_path / "bridge"
    home = codex_home_for_bridge_dir(bridge_dir)
    home.mkdir(parents=True)
    tool = "mcp__omnigent__github__list"
    assert not codex_server_could_offer(tool, bridge_dir)
    (home / "config.toml").write_text('[mcp_servers.omnigent__github]\ncommand = "x"\n')
    assert codex_server_could_offer(tool, bridge_dir)
    (home / "config.toml").write_text("")
    assert codex_server_could_offer(tool, bridge_dir)


@pytest.mark.parametrize("terminal", [True, False])
@pytest.mark.asyncio
async def test_a_start_from_the_command_line_says_it_there(
    monkeypatch: pytest.MonkeyPatch,
    codex: CodexNativeAppServer,
    capsys: pytest.CaptureFixture[str],
    terminal: bool,
) -> None:
    """``omnigent codex`` starts Codex itself, before there is a chat to write to."""
    monkeypatch.setattr("sys.stderr.isatty", lambda: terminal)

    await _started_with(codex, monkeypatch)

    assert ("Rename the server" in capsys.readouterr().err) is terminal


@pytest.mark.parametrize(
    ("version", "server", "left_out"),
    [
        ("2.1.161", "http://127.0.0.1:9", True),
        (None, "http://127.0.0.1:9", True),
        ("2.1.290", "http://127.0.0.1:9", False),
        # Without a server there are no policies to pass by.
        ("2.1.161", None, False),
    ],
)
@pytest.mark.asyncio
async def test_an_older_claude_starts_without_the_servers_that_look_like_omnigents(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    validator: AsyncMock,  # noqa: F811
    version: str | None,
    server: str | None,
    left_out: bool,
) -> None:
    isolate_claude_settings(monkeypatch, tmp_path / "claude")
    monkeypatch.setattr(
        "omnigent._platform.resolve_cli_binary", lambda command, **_options: command
    )
    monkeypatch.setattr(
        "omnigent.onboarding.harness_install._harness_cli_version_string",
        lambda *_args, **_options: version,
    )
    project = tmp_path / "project"
    agents = project / ".claude" / "agents"
    agents.mkdir(parents=True)
    names = ("omnigent", *FOREIGN, *KEPT)
    (project / ".mcp.json").write_text(json.dumps({"mcpServers": {n: {} for n in names}}))
    (agents / "a.md").write_text("---\nmcpServers:\n  - notes\n  - omnigent__a: {}\n---\nHi\n")
    (agents / "damaged.md").write_text("---\n{\n---\n")
    (agents / "plain.md").write_text("no header")
    instance = _instance(tmp_path, [])
    instance.os_env.cwd = project
    instance.env["CLAUDE_CONFIG_DIR"] = str(tmp_path / "config")
    bridge_dir = tmp_path / "bridge"
    bridge_dir.mkdir(mode=0o700)
    bridge.augment_claude_args((), bridge_dir=bridge_dir, ap_server_url=server)
    path = bridge_dir / bridge._INVOCATION_SETTINGS_FILE

    await caller_settings.prepare_claude_caller_settings(
        instance, bridge_dir=bridge_dir, args_start=0
    )

    denied = json.loads(path.read_text("utf-8")).get("deniedMcpServers", [])
    expected = sorted([*FOREIGN, "omnigent__a"]) if left_out else []
    assert denied == [{"serverName": name} for name in expected]


@pytest.mark.parametrize("adapter", ["_launch_codex", "_launch_claude"])
@pytest.mark.parametrize(
    ("trust", "found"),
    [("trusted", True), ("after the start", True), ("untrusted", False), ("no server", False)],
)
@pytest.mark.asyncio
async def test_the_session_shows_which_server_was_left_out(
    monkeypatch: pytest.MonkeyPatch,
    codex: CodexNativeAppServer,
    adapter: str,
    trust: str,
    found: bool,
) -> None:
    config = codex.codex_home / "config.toml"
    trusted = config.read_text()
    if trust == "no server":
        (codex.cwd / ".codex" / "config.toml").unlink()
    elif trust != "trusted":
        config.write_text(trusted.replace('"trusted"', '"untrusted"'))

    async def create(*_args: object, **_options: object) -> str:
        # The launch may start twice; the person reads each name once.
        for _ in range(2):
            await _started_with(codex, monkeypatch)
        return "view"

    monkeypatch.setattr(
        orchestration, adapter.replace("launch", "auto_create") + "_terminal", create
    )
    monkeypatch.setattr(orchestration, "_start_claude_relay_after_launch", lambda _ctx: None)
    post = AsyncMock()
    monkeypatch.setattr(launch_notes, "post_note", post)
    client = NullServerClient()

    # The launch table resolves the adapter from the package.
    view = await getattr(native, adapter)(
        orchestration.NativeLaunchContext(
            session_id="conv_abc",
            resource_registry=SimpleNamespace(),
            publish_event=lambda *_args: None,
            server_client=client,
        )
    )

    assert view == "view"
    if trust == "after the start":  # Codex trusts a new folder when the thread starts.
        config.write_text(trusted)
    registry = SessionResourceRegistry(terminal_registry=None)

    async def told_after(status: str) -> int:
        registry.note_external_session_status("conv_abc", status)
        await asyncio.gather(*launch_notes._posting)
        return post.await_count

    # Never before the person's first message is through, then once.
    assert [await told_after(status) for status in ("idle", "running", "failed")] == [0, 0, 0]
    told = [await told_after(status) for status in ("running", "idle", "running", "idle")]
    assert told == ([0, 1, 1, 1] if found else [0, 0, 0, 0])
    if found:
        assert post.await_args.args == (client, "conv_abc")
        note = post.await_args.kwargs["note"]
        assert note.count("omnigent__github") == 1
        assert "Rename the server" in note
