"""Fork-owned tests: a covered input box logs the screen before failing."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from omnigent.harnesses.claude_native.panel_diagnostics import (
    screen_excerpt,
    wrap_wait_for_prompt_ready,
)


class _Dialog(RuntimeError):
    pass


def test_the_covering_screen_is_logged_and_the_error_kept(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def original(socket_path: str, tmux_target: str, **_kwargs: object) -> None:
        raise _Dialog("A panel is covering Claude Code's input box")

    module = SimpleNamespace(
        ClaudeTerminalDialog=_Dialog,
        _capture_pane=lambda _socket, _target: "\n\n Update available\n Esc to dismiss\n",
    )
    wrapped = wrap_wait_for_prompt_ready(original, module)

    with caplog.at_level(logging.WARNING), pytest.raises(_Dialog):
        wrapped("sock", "target", timeout_s=1.0)

    assert "Update available" in caplog.text and "Esc to dismiss" in caplog.text


def test_the_excerpt_keeps_the_last_shortened_lines() -> None:
    pane = "\n".join(f"line {index} " + "x" * 300 for index in range(60))

    excerpt = screen_excerpt(pane).splitlines()

    assert len(excerpt) == 40 and excerpt[-1].startswith("line 59")
    assert all(len(line) <= 200 for line in excerpt)


def test_other_dialogs_are_not_captured_again() -> None:
    captures: list[str] = []

    def original(socket_path: str, tmux_target: str, **_kwargs: object) -> None:
        raise _Dialog("Claude Code is asking for a password")

    module = SimpleNamespace(
        ClaudeTerminalDialog=_Dialog,
        _capture_pane=lambda _socket, _target: captures.append("x") or "",
    )

    with pytest.raises(_Dialog):
        wrap_wait_for_prompt_ready(original, module)("sock", "target")

    assert captures == []
