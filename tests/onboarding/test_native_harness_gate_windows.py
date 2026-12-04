"""Per-harness native availability on Windows (psmux alias and load-buffer gate)."""

from __future__ import annotations

import click
import pytest

import omnigent.cli_common as cli_common
import omnigent.onboarding.harness_readiness as readiness
from omnigent.native import windows_harness_gate as gate

PSMUX_DIR = "C:/tools/psmux"


def _which(mapping: dict[str, str]):
    return lambda name: mapping.get(name)


ALIAS_OK = _which({"tmux": PSMUX_DIR + "/tmux.exe", "psmux": PSMUX_DIR + "/psmux.exe"})
ALIAS_OTHER = _which({"tmux": "C:/msys/tmux.exe", "psmux": PSMUX_DIR + "/psmux.exe"})
NO_TMUX = _which({"psmux": PSMUX_DIR + "/psmux.exe"})


@pytest.mark.parametrize("base", sorted(gate.PSMUX_UNVERIFIED_LOAD_BUFFER_HARNESSES))
@pytest.mark.parametrize("spelling", ["{}-native", "native-{}"])
def test_load_buffer_harnesses_unavailable_on_windows(base: str, spelling: str) -> None:
    reason = gate.native_harness_unavailable_reason(
        spelling.format(base), windows=True, which=ALIAS_OK
    )

    assert reason is not None and "load-buffer" in reason


def test_agy_alias_is_gated() -> None:
    assert gate.native_harness_unavailable_reason("agy-native", windows=True, which=ALIAS_OK)


@pytest.mark.parametrize("harness", ["claude-native", "codex-native", "pi-native", "qwen-native"])
def test_verified_harnesses_stay_available_with_psmux_alias(harness: str) -> None:
    assert gate.native_harness_unavailable_reason(harness, windows=True, which=ALIAS_OK) is None


@pytest.mark.parametrize("harness", ["pi-native", "opencode-native", "qwen-native"])
@pytest.mark.parametrize("which", [ALIAS_OTHER, NO_TMUX])
def test_tmux_literal_harness_needs_psmux_alias(harness: str, which) -> None:
    reason = gate.native_harness_unavailable_reason(harness, windows=True, which=which)

    assert reason is not None and "psmux" in reason


def test_mux_aware_harnesses_do_not_need_tmux_alias() -> None:
    for harness in ("claude-native", "codex-native"):
        assert gate.native_harness_unavailable_reason(harness, windows=True, which=NO_TMUX) is None


@pytest.mark.parametrize("harness", sorted(readiness.NATIVE_HARNESSES))
def test_posix_availability_is_unchanged(harness: str) -> None:
    assert gate.native_harness_unavailable_reason(harness, windows=False, which=NO_TMUX) is None


def test_readiness_predicate_follows_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readiness, "IS_WINDOWS", True)
    monkeypatch.setattr(readiness, "native_terminal_supported", lambda: True)
    monkeypatch.setattr(gate.shutil, "which", ALIAS_OK)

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
    monkeypatch.setattr(gate.shutil, "which", ALIAS_OK)

    with pytest.raises(click.ClickException, match="load-buffer"):
        cli_common.reject_native_on_windows("cursor")
    # Claude and Codex pass the harness gate but attach the local console, which Windows lacks.
    for harness in ("claude", "codex"):
        with pytest.raises(click.ClickException, match="cannot attach this console"):
            cli_common.reject_native_on_windows(harness)


def test_cli_guard_posix_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_common, "IS_WINDOWS", False)

    cli_common.reject_native_on_windows("cursor")
