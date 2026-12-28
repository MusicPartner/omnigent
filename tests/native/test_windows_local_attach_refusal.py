"""Windows refuses the local console attach cleanly, before any session exists."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import click
import pytest

from omnigent import cli, cli_common, windows_cli_common


def _module(*, windows: bool) -> Any:
    return SimpleNamespace(IS_WINDOWS=windows)


@pytest.mark.parametrize("harness", ["claude", "codex", "copilot"])
def test_native_terminals_refuse_on_windows_with_web_ui_hint(
    monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    from omnigent.native import windows_harness_gate

    monkeypatch.setattr(
        windows_harness_gate, "native_harness_unavailable_reason", lambda *_a, **_k: None
    )
    monkeypatch.setattr("omnigent.terminals.psmux.native_terminal_supported", lambda: True)
    reject = windows_cli_common.wrap_reject_native(_module(windows=True), lambda _h: None)
    with pytest.raises(click.ClickException, match="web UI"):
        reject(harness)


def test_cursor_is_not_refused_by_the_attach_check(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent.native import windows_harness_gate

    monkeypatch.setattr(
        windows_harness_gate, "native_harness_unavailable_reason", lambda *_a, **_k: None
    )
    monkeypatch.setattr("omnigent.terminals.psmux.native_terminal_supported", lambda: True)
    windows_cli_common.wrap_reject_native(_module(windows=True), lambda _h: None)("cursor")


@pytest.mark.parametrize("windows", [True, False], ids=["windows", "posix"])
@pytest.mark.parametrize(
    "harness",
    ["claude-native", "codex-native", "copilot-native", "copilot", "pi-native", "openai-agents"],
)
def test_omni_run_refuses_what_omni_claude_and_omni_codex_refuse(
    monkeypatch: pytest.MonkeyPatch, harness: str, windows: bool
) -> None:
    monkeypatch.setattr(cli_common, "IS_WINDOWS", windows)
    monkeypatch.setattr("omnigent.terminals.psmux.native_terminal_supported", lambda: True)
    dispatched: list[dict[str, Any]] = []
    dispatch = windows_cli_common.wrap_dispatch_native_terminal(
        lambda **options: dispatched.append(options) or True
    )

    command = harness.removesuffix("-native")
    if windows and harness in {"claude-native", "codex-native", "copilot-native"}:
        with pytest.raises(click.ClickException) as refused:
            dispatch(harness=harness, server=None)
        message = windows_cli_common.local_attach_unsupported_message(command)
        assert refused.value.message == message
        assert dispatched == []
    else:
        assert dispatch(harness=harness, server=None) is True
        assert dispatched == [{"harness": harness, "server": None}]


@pytest.mark.parametrize("windows", [True, False], ids=["windows", "posix"])
@pytest.mark.parametrize("command", ["claude", "codex", "copilot", "pi"])
def test_resume_refuses_what_omni_claude_and_omni_codex_refuse(
    monkeypatch: pytest.MonkeyPatch, command: str, windows: bool
) -> None:
    monkeypatch.setattr(cli_common, "IS_WINDOWS", windows)
    monkeypatch.setattr("omnigent.terminals.psmux.native_terminal_supported", lambda: True)
    resolve = windows_cli_common.wrap_resolve_hook_for_key(lambda key, hook: (key, hook))

    # The runner asks the same function for its own hooks.
    assert resolve(command, "input_ready_probe") == (command, "input_ready_probe")
    if windows and command != "pi":
        with pytest.raises(click.ClickException) as refused:
            resolve(command, "run_native")
        message = windows_cli_common.local_attach_unsupported_message(command)
        assert refused.value.message == message
    else:
        assert resolve(command, "run_native") == (command, "run_native")


@pytest.mark.windows_only
@pytest.mark.parametrize("command", ["claude", "codex"])
def test_omni_resume_is_refused_before_a_server_starts(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    from omnigent import resume_dispatch

    monkeypatch.setattr("omnigent.terminals.psmux.native_terminal_supported", lambda: True)
    started: list[str] = []
    monkeypatch.setattr(cli, "_ensure_backend", started.append)
    wrapper = f"{command}-code-native-ui" if command == "claude" else f"{command}-native-ui"

    with pytest.raises(click.ClickException, match="web UI"):
        resume_dispatch._dispatch_wrapper(
            wrapper=wrapper, server="http://localhost:0", session_id="conv_1"
        )
    assert started == []


def test_the_run_command_dispatches_through_the_refusal() -> None:
    assert hasattr(cli._dispatch_native_terminal_harness, "__fork_original__")


@pytest.mark.windows_only
@pytest.mark.parametrize("command", ["claude", "codex"])
def test_omni_run_resume_is_refused_where_it_would_attach(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    from omnigent import chat

    monkeypatch.setattr("omnigent.terminals.psmux.native_terminal_supported", lambda: True)
    wrapper = f"{command}-code-native-ui" if command == "claude" else f"{command}-native-ui"
    monkeypatch.setattr(chat, "_wrapper_label_for_conversation", lambda **_options: wrapper)

    with pytest.raises(click.ClickException, match="web UI"):
        chat._redirect_native_resume_if_needed(
            base_url="http://localhost:0", conversation_id="conv_1", auto_open_conversation=False
        )
