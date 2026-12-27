"""Fork tests: native Copilot's readiness, the version it starts and its shared install step."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import click
import pytest

from omnigent import _platform
from omnigent._fork import copilot_native_policy, patches
from omnigent.errors import OmnigentError
from omnigent.harness_plugins import harness_setup_steps_by_spelling
from omnigent.harnesses.copilot_native import main
from omnigent.host import connect
from omnigent.host.frames import HostInstallHarnessFrame
from omnigent.inner.datamodel import TerminalEnvSpec
from omnigent.native import windows_harness_gate
from omnigent.onboarding import acp_auth, fork_copilot_native, harness_readiness, harness_report
from omnigent.onboarding import fork_copilot_install as cli
from omnigent.onboarding import harness_install as install
from omnigent.onboarding.fork_copilot_native import (
    COPILOT_NATIVE_HARNESSES,
    copilot_native_availability,
    terminal_version,
)
from omnigent.onboarding.harness_report import harness_install_key_for
from omnigent.terminals import psmux

patches.install()


def _resolve_to(monkeypatch: pytest.MonkeyPatch, path: str | None) -> None:
    """The launch's own lookup finds *path*, or no CLI."""

    def resolve() -> str:
        if path is None:
            raise click.ClickException("no CLI")
        return path

    monkeypatch.setattr(main, "resolve_copilot_executable", resolve)


def _program_answers(monkeypatch: pytest.MonkeyPatch, output: str | None) -> Mock:
    """Every program prints *output* for its version; ``None`` is one that never answers."""

    def run(argv: list[str], **options: float) -> subprocess.CompletedProcess[str]:
        if output is None:
            raise subprocess.TimeoutExpired(argv, options["timeout"])
        return subprocess.CompletedProcess(argv, 0, output, "")

    answer = Mock(side_effect=run)
    monkeypatch.setattr("omnigent.inner._proc.run_isolated", answer)
    return answer


@pytest.fixture
def new_program(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever the lookup finds is new enough for the terminal."""
    monkeypatch.setattr(fork_copilot_native, "terminal_version", lambda *_args: "1.0.129")


def _start_refusal(program: str) -> str | None:
    """Return what the start of the terminal refuses *program* with, ``None`` when it runs it."""
    spec = TerminalEnvSpec(command=program, args=["--no-auto-update"])
    try:
        copilot_native_policy._require_http_hooks(spec)
    except OmnigentError as exc:
        return str(exc)
    return None


def _named(version: str) -> str:
    return f"GitHub Copilot CLI {version}.\nRun 'copilot update' to check for updates.\n"


@pytest.mark.parametrize(
    ("output", "too_old"),
    [
        (_named("1.0.81"), "1.0.81"),
        (_named("1.0.118"), "1.0.118"),
        (_named("1.0.119"), None),
        (_named("1.0.129-5"), None),
        (_named("1.0.129-beta.1"), None),
        (_named("1.0.119-4"), "1.0.119-4"),
        (_named("1.0.119-beta.1"), "1.0.119-beta.1"),
        ("Update 1.0.200 available\n" + _named("1.0.81"), "1.0.81"),
        ("GitHub Copilot CLI 1.0.129 Run", "did not report its version"),
        ("1.0.129\n", "did not report its version"),
        ("", "did not report its version"),
    ],
    ids=[
        "old",
        "one-below",
        "minimum",
        "preview",
        "named-preview",
        "preview-of-the-minimum-was-built-before-it",
        "named-preview-of-the-minimum-was-built-before-it",
        "notice-before-the-name",
        "text-after-the-number",
        "number-without-the-name",
        "silent",
    ],
)
def test_the_card_and_the_start_give_the_same_verdict(
    monkeypatch: pytest.MonkeyPatch, output: str, too_old: str | None
) -> None:
    _resolve_to(monkeypatch, "/opt/copilot")
    _program_answers(monkeypatch, output)

    ready, refusal = copilot_native_availability(), _start_refusal("/opt/copilot")

    if too_old is None:
        assert (ready, refusal) == (True, None)
        return
    assert ready == "version-too-low"
    assert refusal is not None
    for part in (f"GitHub Copilot {too_old}", "1.0.119 or newer"):
        assert part in refusal
    assert "'copilot --no-auto-update update'" in refusal


def test_the_advice_names_the_variable_only_when_it_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OMNIGENT_COPILOT_PATH", raising=False)
    assert "OMNIGENT" not in (fork_copilot_native.update_advice("/opt/copilot", "1.0.81") or "")

    monkeypatch.setenv("OMNIGENT_COPILOT_PATH", "/opt/copilot")
    advice = fork_copilot_native.update_advice("/opt/copilot", "1.0.81") or ""
    assert advice.endswith("or remove OMNIGENT_COPILOT_PATH, which names /opt/copilot")


def test_a_slow_answer_does_not_ask_for_an_update(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolve_to(monkeypatch, "/opt/copilot")
    answer = _program_answers(monkeypatch, None)

    assert copilot_native_availability() == "cli-unresponsive"
    refusal = _start_refusal("/opt/copilot")

    assert refusal is not None and "did not report its version within 30 seconds" in refusal
    assert "update" not in refusal.lower()
    assert fork_copilot_native.installed_update_advice() is None
    # The readiness report waits less long than a start does.
    waits = [call.kwargs["timeout"] for call in answer.call_args_list]
    assert waits == [
        install.READINESS_CLI_PROBE_TIMEOUT_S,
        copilot_native_policy._VERSION_TIMEOUT_S,
        install.READINESS_CLI_PROBE_TIMEOUT_S,
    ]


def _program_with_a_newer_download(folder: Path, *, exit_code: int = 0) -> Path:
    """A program that holds 1.0.81 and starts its download unless told not to."""
    if os.name == "nt":
        program = folder / "copilot.cmd"
        program.write_text(
            "@echo off\r\nset v=1.0.129\r\n"
            'if "%1"=="--no-auto-update" set v=1.0.81\r\n'
            f"echo GitHub Copilot CLI %v%.\r\nexit /b {exit_code}\r\n"
        )
    else:
        program = folder / "copilot"
        program.write_text(
            '#!/bin/sh\nv=1.0.129\n[ "$1" = --no-auto-update ] && v=1.0.81\n'
            f'echo "GitHub Copilot CLI $v."\nexit {exit_code}\n'
        )
        program.chmod(0o755)
    return program


def test_a_newer_download_beside_an_old_program_does_not_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = str(_program_with_a_newer_download(tmp_path))
    _resolve_to(monkeypatch, program)
    assert copilot_native_availability() == "version-too-low"
    assert "GitHub Copilot 1.0.81 is too old" in (_start_refusal(program) or "")


def test_a_program_that_fails_or_is_gone_has_no_version(tmp_path: Path) -> None:
    failing = str(_program_with_a_newer_download(tmp_path, exit_code=1))
    assert terminal_version(failing, 30) is None
    assert terminal_version(str(tmp_path / "missing"), 30) is None


def test_a_version_is_kept_until_the_file_the_time_or_a_refresh_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = tmp_path / "copilot.exe"
    program.write_bytes(b"old")
    answer = _program_answers(monkeypatch, _named("1.0.129"))

    def probes_after_two_questions() -> int:
        assert terminal_version(str(program), 1) == terminal_version(str(program), 1) == "1.0.129"
        return answer.call_count

    assert probes_after_two_questions() == 1
    program.write_bytes(b"newer")
    assert probes_after_two_questions() == 2
    install.invalidate_harness_probe_caches()
    assert probes_after_two_questions() == 3
    # An npm launcher stays the same file through an update, so an answer also expires.
    monkeypatch.setattr(install, "_VERSION_PROBE_CACHE_TTL_S", -1)
    program.write_bytes(b"newest")
    assert probes_after_two_questions() == 5


def test_a_change_behind_an_unchanged_launcher_reaches_the_start_and_the_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = tmp_path / "copilot.cmd"
    program.write_bytes(b"launcher")
    _resolve_to(monkeypatch, str(program))
    _program_answers(monkeypatch, _named("1.0.129"))
    assert copilot_native_availability() is True

    _program_answers(monkeypatch, _named("1.0.81"))
    assert "GitHub Copilot 1.0.81 is too old" in (_start_refusal(str(program)) or "")
    assert copilot_native_availability() == "version-too-low"

    # The update that the refusal asked for counts at once.
    _program_answers(monkeypatch, _named("1.0.129"))
    assert copilot_native_availability() is True
    assert fork_copilot_native.installed_update_advice() is None


def test_a_host_without_psmux_hears_of_psmux_before_the_old_program(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolve_to(monkeypatch, "/opt/copilot")
    _program_answers(monkeypatch, _named("1.0.81"))
    monkeypatch.setattr(windows_harness_gate, "IS_WINDOWS", True)
    monkeypatch.setattr(psmux, "native_terminal_supported", lambda: False)

    hint = install.harness_setup_hint("copilot-native")

    assert "psmux was not found" in hint and "1.0.119" not in hint


@pytest.mark.parametrize("found", ["1.0.81", "1.0.129"], ids=["old", "new"])
def test_the_host_the_card_and_the_update_button_give_the_start_s_advice(
    monkeypatch: pytest.MonkeyPatch, found: str
) -> None:
    _resolve_to(monkeypatch, "/opt/copilot")
    _program_answers(monkeypatch, _named(found))
    advice = fork_copilot_native.update_advice("/opt/copilot", found)
    start = SimpleNamespace(state=True, reason=None, program=None)
    monkeypatch.setattr(harness_report, "acp_start", lambda _key: start)
    monkeypatch.setattr(connect, "harness_cli_installed", lambda _key: True)
    monkeypatch.setattr(connect, "harness_cli_version", lambda _key: (found, None))
    monkeypatch.setattr(connect, "gateway_inference_map", dict)
    host = SimpleNamespace(_fresh_harness_state=lambda: ({}, {}))
    monkeypatch.setattr(
        harness_readiness, "native_harness_terminal_supported", lambda _harness: True
    )

    hint = install.harness_setup_hint("copilot-native")
    row = harness_report._probe_harness(cli.COPILOT_CLI_KEY, cli.copilot_cli_install_spec())
    button = connect.HostProcess._handle_install_harness(
        host, HostInstallHarnessFrame(request_id="r", harness="copilot-native")
    )

    if advice is None:
        assert "1.0.119" not in hint and row.cannot_start is None and button.status == "ok"
        return
    assert hint == advice
    # The row is Copilot ACP's too, which starts; only the terminal's card gets the refusal.
    assert row.cannot_start is None
    assert row.terminal == (found, f"{advice}.")
    assert (button.status, button.error) == ("failed", f"{advice}.")


@pytest.mark.parametrize(
    ("found", "refused"),
    [("1.0.81", True), (None, True), ("1.0.125", False), ("1.0.129", False)],
    ids=["refused", "refused-and-unread", "differs", "same"],
)
def test_each_card_shows_the_version_its_harness_runs(
    monkeypatch: pytest.MonkeyPatch, found: str | None, refused: bool
) -> None:
    """Copilot prints its newest download, which the terminal does not start."""
    _resolve_to(monkeypatch, "/opt/copilot")
    _program_answers(monkeypatch, _named(found) if found else "not Copilot")
    start = SimpleNamespace(state=True, reason=None, program="/opt/copilot")
    monkeypatch.setattr(harness_report, "acp_start", lambda _key: start)
    monkeypatch.setattr(harness_report, "starts_another_program", lambda _program: False)
    monkeypatch.setattr(
        harness_report, "_program_version", lambda _spec, _program: (True, "1.0.129")
    )
    probed = harness_report._probe_harness(cli.COPILOT_CLI_KEY, cli.copilot_cli_install_spec())
    monkeypatch.setattr(harness_report, "_probe_all", lambda: [probed])

    (row,) = harness_report.build_harness_report()

    assert (row.installed_version, row.cannot_start) == ("1.0.129", None)
    if found == "1.0.129":
        assert row.terminal is None
        return
    assert row.terminal is not None
    assert row.terminal["installed_version"] == found
    assert (row.terminal["cannot_start"] is not None) is refused


@pytest.mark.parametrize(
    ("terminal", "path", "expected"),
    [
        (True, None, "binary-missing"),
        (True, "/opt/copilot", True),
        # A host without psmux keeps upstream's answer, with or without the CLI.
        (False, None, False),
        (False, "/opt/copilot", False),
    ],
)
@pytest.mark.usefixtures("new_program")
def test_the_full_map_the_periodic_check_and_the_launch_check_agree(
    monkeypatch: pytest.MonkeyPatch, terminal: bool, path: str | None, expected: object
) -> None:
    _resolve_to(monkeypatch, path)
    # The person's own ACP entry starts another program, which says nothing about the CLI.
    entry = {"name": "Copilot CLI", "command": "python --acp"}
    monkeypatch.setattr(acp_auth, "load_config", lambda: {"acp": {"agents": [entry]}})
    monkeypatch.setattr(
        harness_readiness, "native_harness_terminal_supported", lambda _harness: terminal
    )
    monkeypatch.setattr(harness_readiness, "tmux_unavailable_reason", lambda: None)
    connect._invalidate_quick_probe_cache()

    full = harness_readiness.configured_harness_map()
    published = {harness: full[harness] for harness in COPILOT_NATIVE_HARNESSES}

    assert published == dict.fromkeys(COPILOT_NATIVE_HARNESSES, expected)
    for harness in COPILOT_NATIVE_HARNESSES:
        assert harness_readiness.harness_is_configured(harness) is (expected is True)
    assert connect._unavailable_harness_became_ready(published) is False


@pytest.mark.usefixtures("new_program")
def test_an_installed_cli_ends_the_missing_state_in_the_periodic_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolve_to(monkeypatch, "/opt/copilot")
    monkeypatch.setattr(
        harness_readiness, "native_harness_terminal_supported", lambda _harness: True
    )
    connect._invalidate_quick_probe_cache()
    assert connect._unavailable_harness_became_ready({"copilot-native": "binary-missing"}) is True


@pytest.mark.usefixtures("new_program")
def test_a_cli_named_only_in_the_environment_counts_as_installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    program = tmp_path / ("copilot.exe" if _platform.IS_WINDOWS else "copilot")
    program.write_bytes(b"")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setenv("OMNIGENT_COPILOT_PATH", str(program))
    assert copilot_native_availability() is True
    monkeypatch.setenv("OMNIGENT_COPILOT_PATH", str(tmp_path / "gone.exe"))
    assert copilot_native_availability() == "binary-missing"


@pytest.mark.parametrize("is_windows", [True, False], ids=["windows", "elsewhere"])
def test_native_copilot_shares_the_install_step_of_the_cli(
    monkeypatch: pytest.MonkeyPatch, is_windows: bool
) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)
    monkeypatch.setattr(cli, "copilot_cli_path", lambda: None)
    for harness in COPILOT_NATIVE_HARNESSES:
        assert harness in install.ui_installable_harnesses()
        assert install.ui_install_key(harness) == "acp:copilot-cli"
        assert install.ui_setup_steps(harness) == install.ui_setup_steps("acp:copilot-cli")
        # The update route resolves its key here; a sub-agent's launch check, below.
        assert harness_install_key_for(harness) == "acp:copilot-cli"
        assert install.missing_harness_cli(harness) == cli.copilot_cli_install_spec()
    assert harness_setup_steps_by_spelling()["copilot-native"][0]["action"] == "install"
