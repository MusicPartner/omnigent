"""``omni claude``, ``omni codex`` and ``omni run`` need psmux on Windows, and say so early."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import click
import pytest

from omnigent import cli, cli_common, windows_cli_common
from omnigent.harnesses.claude_native import main as claude_main

_ATTACHING = ("claude", "codex", "copilot")


@pytest.fixture(params=[True, False], ids=["psmux", "no-psmux"])
def psmux(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> bool:
    """A Windows host with or without a psmux that can hold a native terminal."""
    monkeypatch.setattr(cli_common, "IS_WINDOWS", True)
    monkeypatch.setattr(
        "omnigent.terminals.psmux.native_terminal_supported", lambda: request.param
    )
    return request.param


@pytest.mark.parametrize("command", _ATTACHING)
def test_run_and_resume_are_refused_only_without_psmux(psmux: bool, command: str) -> None:
    dispatch = windows_cli_common.wrap_dispatch_native_terminal(lambda **_options: True)
    resolve = windows_cli_common.wrap_resolve_hook_for_key(lambda key, hook: (key, hook))
    # The runner asks the same function for its own hooks.
    assert resolve(command, "input_ready_probe") == (command, "input_ready_probe")
    if psmux:
        cli_common.reject_native_on_windows(command)
        assert dispatch(harness=f"{command}-native", server=None) is True
        assert resolve(command, "run_native") == (command, "run_native")
        return
    for start in (
        lambda: cli_common.reject_native_on_windows(command),
        lambda: dispatch(harness=f"{command}-native", server=None),
        lambda: resolve(command, "run_native"),
    ):
        with pytest.raises(click.ClickException, match="not supported on Windows"):
            start()


def test_other_harnesses_run_without_psmux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_common, "IS_WINDOWS", True)
    monkeypatch.setattr("omnigent.terminals.psmux.native_terminal_supported", lambda: False)
    dispatch = windows_cli_common.wrap_dispatch_native_terminal(lambda **_options: True)
    for harness in ("copilot", "openai-agents"):
        assert dispatch(harness=harness, server=None) is True


@pytest.mark.windows_only
@pytest.mark.parametrize("command", ["claude", "codex"])
def test_omni_resume_is_refused_before_a_server_starts(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    from omnigent import resume_dispatch

    monkeypatch.setattr("omnigent.terminals.psmux.native_terminal_supported", lambda: False)
    started: list[str] = []
    monkeypatch.setattr(cli, "_ensure_backend", started.append)
    wrapper = f"{command}-code-native-ui" if command == "claude" else f"{command}-native-ui"

    with pytest.raises(click.ClickException, match="not supported on Windows"):
        resume_dispatch._dispatch_wrapper(
            wrapper=wrapper, server="http://localhost:0", session_id="conv_1"
        )
    assert started == []


def test_the_run_command_dispatches_through_the_refusal() -> None:
    assert hasattr(cli._dispatch_native_terminal_harness, "__fork_original__")


@pytest.mark.windows_only
async def test_a_terminal_on_another_computer_is_shown_in_the_web_ui_only() -> None:
    """Upstream's attach over the network sets up the console with ``termios``."""
    from omnigent.harnesses.codex_native import main as codex_main

    prepared: Any = SimpleNamespace(tmux_socket=None, tmux_target=None)
    assert claude_main._can_attach_direct_tmux(prepared) is False
    assert codex_main.attach_local_terminal is claude_main.attach_local_terminal
    with pytest.raises(click.ClickException, match="web UI"):
        await claude_main.attach_local_terminal("ws://server.example.com/attach", headers={})
