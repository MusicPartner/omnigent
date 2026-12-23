"""Per-harness native availability on Windows (the load-buffer gate)."""

from __future__ import annotations

import shutil

import click
import pytest

import omnigent.cli_common as cli_common
import omnigent.onboarding.harness_readiness as readiness
from omnigent.native import windows_harness_gate as gate


@pytest.mark.parametrize("base", sorted(gate.PSMUX_UNVERIFIED_LOAD_BUFFER_HARNESSES))
@pytest.mark.parametrize("spelling", ["{}-native", "native-{}"])
def test_load_buffer_harnesses_unavailable_on_windows(base: str, spelling: str) -> None:
    reason = gate.native_harness_unavailable_reason(spelling.format(base), windows=True)

    assert reason is not None and "load-buffer" in reason


def test_agy_alias_is_gated() -> None:
    assert gate.native_harness_unavailable_reason("agy-native", windows=True)


@pytest.mark.parametrize(
    "harness", ["claude-native", "codex-native", "opencode-native", "pi-native", "qwen-native"]
)
def test_psmux_alone_makes_a_harness_available(
    harness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every launch resolves psmux itself, so no ``tmux`` alias has to be on PATH."""
    monkeypatch.setattr(readiness, "IS_WINDOWS", True)
    monkeypatch.setattr(readiness, "native_terminal_supported", lambda: True)
    monkeypatch.setattr(shutil, "which", lambda name, *_, **__: None if name == "tmux" else name)

    assert readiness.native_harness_terminal_supported(harness) is True


@pytest.mark.parametrize("harness", sorted(readiness.NATIVE_HARNESSES))
def test_posix_availability_is_unchanged(harness: str) -> None:
    assert gate.native_harness_unavailable_reason(harness, windows=False) is None


def test_readiness_predicate_follows_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readiness, "IS_WINDOWS", True)
    monkeypatch.setattr(readiness, "native_terminal_supported", lambda: True)

    assert readiness.native_harness_terminal_supported("cursor-native") is False
    assert readiness.native_harness_terminal_supported("claude-native") is True
    assert readiness._harness_availability("cursor-native") is False
    assert readiness._harness_availability_core("goose-native") is False
    assert readiness.harness_is_configured("kiro-native") is False


def test_readiness_posix_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readiness, "IS_WINDOWS", False)
    monkeypatch.setattr(readiness, "native_terminal_supported", lambda: True)

    assert readiness.native_harness_terminal_supported("cursor-native") is True


def test_cli_guard_refuses_gated_harness(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_common, "IS_WINDOWS", True)
    monkeypatch.setattr(cli_common, "native_terminal_supported", lambda: True)

    with pytest.raises(click.ClickException, match="load-buffer"):
        cli_common.reject_native_on_windows("cursor")
    # Claude and Codex pass the harness gate but attach the local console, which Windows lacks.
    for harness in ("claude", "codex"):
        with pytest.raises(click.ClickException, match="cannot attach this console"):
            cli_common.reject_native_on_windows(harness)


def test_cli_guard_posix_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_common, "IS_WINDOWS", False)

    cli_common.reject_native_on_windows("cursor")
