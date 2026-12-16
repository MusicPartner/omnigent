"""Codex app-server launch enables the MCP tool-list-changed feature flag from 0.164.0.

Omnigent's relay MCP server advertises ``tools.listChanged``; an MCP server added
after launch reaches Codex only when ``features.mcp_tool_list_changed`` is on.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from omnigent.harnesses.codex_native import app_server as codex_native_app_server
from omnigent.harnesses.codex_native.app_server import CodexNativeAppServer
from tests.harnesses.codex_native.app_server._support import _set_codex_version, _test_app_server

_FLAG_OVERRIDE = "features.mcp_tool_list_changed=true"


class _StopAfterLaunch(Exception):
    """Ends :meth:`CodexNativeAppServer.start` once the launch argv is captured."""


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ((0, 178, 0), _FLAG_OVERRIDE),
        ((0, 164, 0), _FLAG_OVERRIDE),
        ((0, 163, 0), None),
        ((0, 163, 9), None),
        (None, None),
    ],
)
def test_mcp_tool_list_changed_override_starts_at_0_164(
    version: tuple[int, int, int] | None, expected: str | None
) -> None:
    """The flag is set from 0.164.0 and withheld from older or unknown CLIs."""
    assert codex_native_app_server._mcp_tool_list_changed_override(version) == expected


@pytest.mark.parametrize(
    ("version", "flag_expected"),
    [((0, 178, 0), True), ((0, 163, 0), False), (None, False)],
)
async def test_start_launch_argv_carries_mcp_tool_list_changed_flag_by_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    version: tuple[int, int, int] | None,
    flag_expected: bool,
) -> None:
    """The app-server argv carries the flag as a ``-c`` override before ``app-server``."""
    source = tmp_path / "source"
    source.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(source))
    _set_codex_version(monkeypatch, version)

    real_build = codex_native_app_server._build_native_codex_app_server_argv
    captured: list[list[str]] = []

    def _capture_argv(**kwargs: Any) -> list[str]:
        argv = real_build(**kwargs)
        captured.append(argv)
        # Launch a harmless child instead of codex; the argv is what is under test.
        return [sys.executable, "-c", "import time; time.sleep(60)"]

    async def _stop_before_ready(_self: CodexNativeAppServer) -> None:
        raise _StopAfterLaunch

    monkeypatch.setattr(
        codex_native_app_server, "_build_native_codex_app_server_argv", _capture_argv
    )
    monkeypatch.setattr(CodexNativeAppServer, "_wait_until_ready", _stop_before_ready)
    server = _test_app_server(tmp_path, tmp_path / "private", tmp_path / "bridge", tmp_path)
    server.session_id = "mcp-tool-list-changed-session"
    server.reconcile_process_registry = False

    with pytest.raises(_StopAfterLaunch):
        await server.start()

    # Model discovery launches its own app-server before the session one, and it
    # never carries the session's MCP relay; only the session launch is under test.
    session_launches = [argv for argv in captured if "codex-model-probe-" not in argv[0]]
    assert len(session_launches) == 1
    argv = session_launches[0]
    subcommand = argv.index("app-server")
    if flag_expected:
        flag_index = argv.index(_FLAG_OVERRIDE)
        assert argv[flag_index - 1] == "-c"
        assert flag_index < subcommand
    else:
        assert not any("mcp_tool_list_changed" in arg for arg in argv)
