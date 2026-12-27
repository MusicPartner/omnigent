"""Per-harness native availability on Windows (the load-buffer gate)."""

from __future__ import annotations

import shutil
from importlib import import_module
from typing import Any

import click
import pytest
from click.testing import CliRunner

import omnigent.cli_common as cli_common
import omnigent.onboarding.harness_readiness as readiness
from omnigent.native import windows_harness_gate as gate


@pytest.mark.parametrize("base", sorted(gate.PSMUX_UNVERIFIED_LOAD_BUFFER_HARNESSES))
@pytest.mark.parametrize("spelling", ["{}-native", "native-{}"])
def test_load_buffer_harnesses_unavailable_on_windows(base: str, spelling: str) -> None:
    reason = gate.native_harness_unavailable_reason(spelling.format(base), windows=True)

    assert reason is not None and "is not available on Windows yet" in reason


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
    monkeypatch.setattr("omnigent.terminals.psmux.native_terminal_supported", lambda: True)

    with pytest.raises(click.ClickException, match="terminal is not available on Windows yet"):
        cli_common.reject_native_on_windows("cursor")
    # Claude and Codex pass the harness gate but attach the local console, which Windows lacks.
    for harness in ("claude", "codex"):
        with pytest.raises(click.ClickException, match="cannot attach this console"):
            cli_common.reject_native_on_windows(harness)


def test_cli_guard_posix_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_common, "IS_WINDOWS", False)

    cli_common.reject_native_on_windows("cursor")


@pytest.fixture
def refused_launches(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Run as Windows with psmux and record every launch that gets past the refusal."""
    started: list[str] = []
    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    monkeypatch.setattr(cli_common, "IS_WINDOWS", True)
    monkeypatch.setattr("omnigent.terminals.psmux.native_terminal_supported", lambda: True)
    monkeypatch.setattr("omnigent.cli._ensure_backend", lambda _server: "http://localhost:0")
    monkeypatch.setattr("omnigent.cli._load_effective_config", dict)
    for base in gate.PSMUX_UNVERIFIED_LOAD_BUFFER_HARNESSES:
        main = import_module(f"omnigent.harnesses.{base}_native.main")
        monkeypatch.setattr(main, "_preflight_local_tools", lambda *_a: None)
        monkeypatch.setattr(
            main, "_run_with_remote_server", lambda *_a, base=base, **_k: started.append(base)
        )
    return started


@pytest.mark.parametrize("base", sorted(gate.PSMUX_UNVERIFIED_LOAD_BUFFER_HARNESSES))
@pytest.mark.parametrize("arguments", [["{}"], ["run", "--harness", "{}-native"]], ids=" ".join)
def test_launch_command_says_why_before_a_session(
    refused_launches: list[str], base: str, arguments: list[str]
) -> None:
    from omnigent.cli import cli

    result = CliRunner().invoke(cli, [argument.format(base) for argument in arguments])

    assert result.exit_code == 1
    assert f"The {base.capitalize()} terminal is not available on Windows yet" in result.output
    assert refused_launches == []


@pytest.mark.parametrize("base", sorted(gate.PSMUX_UNVERIFIED_LOAD_BUFFER_HARNESSES))
def test_resume_says_why_before_a_session(refused_launches: list[str], base: str) -> None:
    from omnigent import resume_dispatch

    launch: Any = resume_dispatch._dispatch_wrapper
    with pytest.raises(click.ClickException, match="terminal is not available on Windows yet"):
        launch(wrapper=f"{base}-native-ui", server="http://localhost:0", session_id="conv_1")
    assert refused_launches == []
