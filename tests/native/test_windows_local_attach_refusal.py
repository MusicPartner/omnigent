"""Windows refuses the local console attach cleanly, before any session exists."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import click
import pytest

from omnigent import windows_cli_common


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
