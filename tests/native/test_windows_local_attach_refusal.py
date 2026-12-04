"""Windows refuses the local console attach cleanly, before any session exists."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import click
import pytest

from omnigent import _platform, windows_cli_common


def _module(*, windows: bool) -> Any:
    return SimpleNamespace(IS_WINDOWS=windows, native_terminal_supported=lambda: True)


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_claude_and_codex_refuse_on_windows_with_web_ui_hint(
    monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    from omnigent.native import windows_harness_gate

    monkeypatch.setattr(
        windows_harness_gate, "native_harness_unavailable_reason", lambda *_a, **_k: None
    )
    reject = windows_cli_common.wrap_reject_native(_module(windows=True), lambda _h: None)
    with pytest.raises(click.ClickException, match="web UI"):
        reject(harness)


def test_cursor_is_not_refused_by_the_attach_check(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent.native import windows_harness_gate

    monkeypatch.setattr(
        windows_harness_gate, "native_harness_unavailable_reason", lambda *_a, **_k: None
    )
    windows_cli_common.wrap_reject_native(_module(windows=True), lambda _h: None)("cursor")


def test_antigravity_refuses_on_windows_without_calling_the_original(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []
    wrapped = windows_cli_common.wrap_antigravity_launch(None, lambda **_k: calls.append(1))
    monkeypatch.setattr(_platform, "IS_WINDOWS", True)
    with pytest.raises(click.ClickException, match="web UI"):
        wrapped(server=None, session_id=None)
    assert calls == []


def test_antigravity_calls_the_original_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    wrapped = windows_cli_common.wrap_antigravity_launch(None, lambda **_k: "ran")
    monkeypatch.setattr(_platform, "IS_WINDOWS", False)
    assert wrapped(server=None, session_id=None) == "ran"
