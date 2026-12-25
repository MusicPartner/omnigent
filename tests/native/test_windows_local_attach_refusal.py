"""Windows refuses the local console attach cleanly, before any session exists."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import click
import pytest

from omnigent import cli, cli_common, windows_cli_common


def _module(*, windows: bool) -> Any:
    return SimpleNamespace(IS_WINDOWS=windows)


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_claude_and_codex_refuse_on_windows_with_web_ui_hint(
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
    "harness", ["claude-native", "codex-native", "pi-native", "openai-agents"]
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
    if windows and command in {"claude", "codex"}:
        with pytest.raises(click.ClickException) as refused:
            dispatch(harness=harness, server=None)
        message = windows_cli_common.local_attach_unsupported_message(command)
        assert refused.value.message == message
        assert dispatched == []
    else:
        assert dispatch(harness=harness, server=None) is True
        assert dispatched == [{"harness": harness, "server": None}]


def test_the_run_command_dispatches_through_the_refusal() -> None:
    assert hasattr(cli._dispatch_native_terminal_harness, "__fork_original__")
