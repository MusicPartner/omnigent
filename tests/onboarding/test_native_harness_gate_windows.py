"""Which harnesses Windows refuses, in a terminal and without one."""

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
from omnigent.onboarding import harness_install


@pytest.mark.parametrize("base", sorted(gate.WINDOWS_REFUSED_TERMINALS))
@pytest.mark.parametrize("spelling", ["{}-native", "native-{}"])
def test_refused_terminals_are_unavailable_on_windows(base: str, spelling: str) -> None:
    reason = gate.harness_unavailable_reason(spelling.format(base), windows=True)

    assert reason is not None and "is not available on Windows yet" in reason


@pytest.mark.parametrize(
    ("harness", "subject"),
    [
        ("agy-native", "The Antigravity terminal"),
        ("opencode-native", "The OpenCode terminal"),
        ("opencode", "The OpenCode terminal"),
        ("pi-native", "Pi"),
        ("pi", "Pi"),
        ("qwen-native", "Qwen Code"),
        ("qwen", "Qwen Code"),
        ("qwen-code", "Qwen Code"),
    ],
)
def test_the_reason_names_the_harness(harness: str, subject: str) -> None:
    reason = gate.harness_unavailable_reason(harness, windows=True)

    assert reason == f"{subject} is not available on Windows yet. Choose another agent."


@pytest.mark.parametrize("harness", ["goose", "cursor", "hermes", "acp:goose", "claude-sdk"])
def test_a_refused_terminal_does_not_refuse_the_harness_without_one(harness: str) -> None:
    assert gate.harness_unavailable_reason(harness, windows=True) is None


@pytest.mark.parametrize("harness", ["claude-native", "codex-native"])
def test_psmux_alone_makes_a_harness_available(
    harness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every launch resolves psmux itself, so no ``tmux`` alias has to be on PATH."""
    monkeypatch.setattr(readiness, "IS_WINDOWS", True)
    monkeypatch.setattr(readiness, "native_terminal_supported", lambda: True)
    monkeypatch.setattr(shutil, "which", lambda name, *_, **__: None if name == "tmux" else name)

    assert readiness.native_harness_terminal_supported(harness) is True


@pytest.mark.parametrize("harness", sorted({*readiness.NATIVE_HARNESSES, "pi", "qwen"}))
def test_posix_availability_is_unchanged(harness: str) -> None:
    assert gate.harness_unavailable_reason(harness, windows=False) is None


def test_readiness_predicate_follows_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readiness, "IS_WINDOWS", True)
    monkeypatch.setattr(readiness, "native_terminal_supported", lambda: True)

    assert readiness.native_harness_terminal_supported("cursor-native") is False
    assert readiness.native_harness_terminal_supported("claude-native") is True
    assert readiness._harness_availability("cursor-native") is False
    assert readiness._harness_availability_core("goose-native") is False
    assert readiness.harness_is_configured("kiro-native") is False
    for harness in ("pi", "qwen", "qwen-code"):
        assert readiness.harness_is_configured(harness) is False


def test_readiness_posix_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readiness, "IS_WINDOWS", False)
    monkeypatch.setattr(readiness, "native_terminal_supported", lambda: True)

    assert readiness.native_harness_terminal_supported("cursor-native") is True


def test_cli_guard_refuses_gated_harness(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_common, "IS_WINDOWS", True)
    monkeypatch.setattr("omnigent.terminals.psmux.native_terminal_supported", lambda: True)

    with pytest.raises(click.ClickException, match="terminal is not available on Windows yet"):
        cli_common.reject_native_on_windows("cursor")
    for harness in ("claude", "codex"):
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
    for base in gate.WINDOWS_REFUSED_TERMINALS:
        main = import_module(f"omnigent.harnesses.{base}_native.main")
        monkeypatch.setattr(main, "_preflight_local_tools", lambda *_a: None)
        monkeypatch.setattr(
            main, "_run_with_remote_server", lambda *_a, base=base, **_k: started.append(base)
        )
    return started


@pytest.mark.parametrize("base", sorted(gate.WINDOWS_REFUSED_TERMINALS))
@pytest.mark.parametrize("arguments", [["{}"], ["run", "--harness", "{}-native"]], ids=" ".join)
def test_launch_command_says_why_before_a_session(
    refused_launches: list[str], base: str, arguments: list[str]
) -> None:
    _assert_refused([argument.format(base) for argument in arguments], base)
    assert refused_launches == []


@pytest.mark.parametrize("harness", ["pi", "qwen", "opencode"])
def test_run_says_why_for_a_harness_without_a_terminal(
    refused_launches: list[str], harness: str
) -> None:
    _assert_refused(["run", "--harness", harness], harness)
    assert refused_launches == []


def _assert_refused(arguments: list[str], base: str) -> None:
    from omnigent.cli import cli

    result = CliRunner().invoke(cli, arguments)

    assert result.exit_code == 1
    reason = gate.harness_unavailable_reason(f"{base}-native", windows=True)
    assert reason is not None and reason in result.output


@pytest.mark.parametrize("previous_version", [None, "1.0.0"], ids=["install", "update"])
@pytest.mark.parametrize("key", ["devin", "opencode", "pi", "qwen"])
def test_a_refused_harness_is_not_installed(
    monkeypatch: pytest.MonkeyPatch, key: str, previous_version: str | None
) -> None:
    """OpenCode's installer would run ``bash -c``, which on Windows can open WSL."""
    ran: list[Any] = []
    monkeypatch.setattr(harness_install, "_run_installer", lambda *a, **_k: ran.append(a))
    monkeypatch.setattr(gate, "IS_WINDOWS", True)

    result = harness_install.try_install_harness_cli(key, previous_version=previous_version)

    assert result == (False, gate.harness_unavailable_reason(key))
    assert ran == []


def test_an_old_pi_is_not_told_to_upgrade_where_no_pi_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.harnesses.pi_native import main

    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    main.check_pi_cli_version_floor((0, 0, 1))
    monkeypatch.setattr(gate, "IS_WINDOWS", False)
    with pytest.raises(main.PiNativeCliOutdatedError):
        main.check_pi_cli_version_floor((0, 0, 1))


@pytest.mark.parametrize("base", sorted(gate.WINDOWS_REFUSED_TERMINALS))
def test_resume_says_why_before_a_session(refused_launches: list[str], base: str) -> None:
    from omnigent import resume_dispatch

    launch: Any = resume_dispatch._dispatch_wrapper
    with pytest.raises(click.ClickException, match="is not available on Windows yet"):
        launch(wrapper=f"{base}-native-ui", server="http://localhost:0", session_id="conv_1")
    assert refused_launches == []
