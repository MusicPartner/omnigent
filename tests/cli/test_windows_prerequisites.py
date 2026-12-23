"""Windows prerequisites: detection, fixes, the CLI and the host-start notice."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner

from omnigent import windows_prerequisites as prereq
from omnigent import windows_prerequisites_cli as prereq_cli
from omnigent.terminals import psmux as psmux_module

_WINGET_FLAGS = (
    "-e",
    "--accept-package-agreements",
    "--accept-source-agreements",
    "--disable-interactivity",
)


def _fake_psmux(monkeypatch: pytest.MonkeyPatch, output: str | Exception) -> None:
    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if isinstance(output, Exception):
            raise output
        return subprocess.CompletedProcess(argv, 0, output, "")

    monkeypatch.setattr(psmux_module.subprocess, "run", fake_run)
    monkeypatch.setattr(prereq, "winget_available", lambda: True)


@pytest.mark.parametrize(
    ("output", "state", "version"),
    [
        ("psmux 3.4.0", prereq.OK, "3.4.0"),
        ("psmux 3.3.8", prereq.OUTDATED, "3.3.8"),
        ("garbage", prereq.UNKNOWN, None),
        (FileNotFoundError("psmux"), prereq.MISSING, None),
    ],
)
def test_psmux_status(
    monkeypatch: pytest.MonkeyPatch, output: str | Exception, state: str, version: str | None
) -> None:
    _fake_psmux(monkeypatch, output)
    status = prereq.check_prerequisite("psmux")
    assert (status.state, status.detected, status.minimum) == (state, version, "3.4.0")
    assert status.required


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("psmux 3.4.0", ()),
        ("psmux 3.3.8", ("psmux is outdated", "3.4.0", "winget upgrade")),
        (FileNotFoundError("psmux"), ("psmux is missing", "3.4.0", "winget install")),
    ],
)
def test_setup_asks_for_psmux_not_tmux(
    monkeypatch: pytest.MonkeyPatch, output: str | Exception, expected: tuple[str, ...]
) -> None:
    from omnigent import cli_config
    from omnigent.native import mux

    monkeypatch.setattr(mux, "_HOST_MUX_IS_WINDOWS", True)
    monkeypatch.setattr(shutil, "which", lambda *_, **__: None)
    _fake_psmux(monkeypatch, output)
    problem = cli_config._tmux_dependency_problem()
    assert (problem is None) is (not expected)
    assert all(part in (problem or "") for part in expected)
    assert "brew" not in (problem or "")


def test_psmux_fix_argv_per_state(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_psmux(monkeypatch, "psmux 3.3.8")
    assert prereq.check_prerequisite("psmux").fix_argv == (
        "winget",
        "upgrade",
        "--id",
        "marlocarlo.psmux",
        *_WINGET_FLAGS,
    )
    _fake_psmux(monkeypatch, FileNotFoundError("psmux"))
    assert prereq.check_prerequisite("psmux").fix_argv == (
        "winget",
        "install",
        "--id",
        "marlocarlo.psmux",
        *_WINGET_FLAGS,
    )


def test_missing_winget_reports_how_to_get_it_and_skips_fixes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_psmux(monkeypatch, "psmux 3.3.8")
    monkeypatch.setattr(prereq, "winget_available", lambda: False)
    status = prereq.check_prerequisite("psmux")
    assert status.fix_argv is None
    assert "App Installer" in status.hint
    assert not prereq.fix_prerequisite(status, runner=pytest.fail).success


def test_copilot_cli_is_installed_with_winget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prereq, "winget_available", lambda: True)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    status = prereq.check_prerequisite("copilot")
    assert status.state == prereq.MISSING
    assert status.fix_argv is not None
    assert status.fix_argv[:4] == ("winget", "install", "--id", "GitHub.Copilot")
    assert not status.required


@pytest.mark.parametrize(
    ("found", "winget", "expected"),
    [
        ("C:/Git/cmd/git.exe", True, ()),
        (None, True, ("Git was not found on PATH", "winget install --id Git.Git")),
        (None, False, ("Git was not found on PATH", "App Installer")),
    ],
)
def test_setup_and_doctor_name_a_missing_git(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    found: str | None,
    winget: bool,
    expected: tuple[str, ...],
) -> None:
    monkeypatch.setattr(prereq, "_which", lambda name: found)
    monkeypatch.setattr(prereq, "winget_available", lambda: winget)
    monkeypatch.setattr(prereq, "CHECKS", {"git": prereq.CHECKS["git"]})

    doctor = CliRunner().invoke(prereq_cli.prerequisites_command, [])
    prereq_cli.run_setup_step()
    setup = capsys.readouterr().out

    assert doctor.exit_code == (1 if expected else 0)
    assert all(part in doctor.output and part in setup for part in expected)
    assert bool(setup) is bool(expected)


def test_agent_cli_fix_reuses_harness_install_command(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent.onboarding import harness_install

    monkeypatch.setattr(harness_install, "harness_cli_binary", lambda key: None)
    monkeypatch.setattr(shutil, "which", lambda name: f"C:/bin/{name}.cmd")
    status = prereq.check_prerequisite("codex")
    assert status.state == prereq.MISSING
    assert status.fix_argv == ("npm", "install", "-g", "@openai/codex")


def test_fix_refuses_psmux_upgrade_while_servers_run(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_psmux(monkeypatch, "psmux 3.3.8")
    status = prereq.check_prerequisite("psmux")
    result = prereq.fix_prerequisite(status, runner=pytest.fail, psmux_running=lambda: True)
    assert not result.success
    assert "close Omnigent sessions first" in result.message


def test_fix_runs_argv_then_rechecks(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_psmux(monkeypatch, "psmux 3.3.8")
    status = prereq.check_prerequisite("psmux")
    monkeypatch.setattr(shutil, "which", lambda name: f"C:/bin/{name}.exe")
    calls: list[list[str]] = []

    def runner(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        calls.append(argv)
        assert kwargs["timeout"] == prereq.FIX_TIMEOUT_S
        _fake_psmux(monkeypatch, "psmux 3.4.0")  # the upgrade landed
        return SimpleNamespace(returncode=0, stdout="done", stderr="")

    result = prereq.fix_prerequisite(status, runner=runner, psmux_running=lambda: False)
    assert result.success
    assert result.status.state == prereq.OK
    assert calls[0][0] == "C:/bin/winget.exe"
    assert calls[0][1:4] == ["upgrade", "--id", "marlocarlo.psmux"]


def test_fix_reports_failed_installer(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_psmux(monkeypatch, FileNotFoundError("psmux"))
    status = prereq.check_prerequisite("psmux")
    failing = SimpleNamespace(returncode=5, stdout="", stderr="boom")
    result = prereq.fix_prerequisite(status, runner=lambda argv, **kwargs: failing)
    assert not result.success
    assert result.message == "exit code 5"
    assert "boom" in result.output_tail


def _stub_checks(monkeypatch: pytest.MonkeyPatch, outdated: bool) -> None:
    state = prereq.OUTDATED if outdated else prereq.OK
    status = prereq.PrerequisiteStatus(
        "psmux", "psmux", True, state, "3.3.8", "3.4.0", ("winget", "upgrade"), "winget upgrade"
    )
    monkeypatch.setattr(prereq, "CHECKS", {"psmux": lambda: status})


def test_cli_json_output(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_checks(monkeypatch, outdated=True)
    result = CliRunner().invoke(prereq_cli.prerequisites_command, ["--json"])
    payload = json.loads(result.output)
    assert payload["prerequisites"][0]["state"] == "outdated"
    assert payload["prerequisites"][0]["fix_argv"] == ["winget", "upgrade"]
    assert result.exit_code == 1


def test_cli_fix_yes_calls_fixer(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_checks(monkeypatch, outdated=True)
    fixed: list[str] = []

    def fixer(status: prereq.PrerequisiteStatus, **kwargs: Any) -> prereq.FixResult:
        fixed.append(status.key)
        return prereq.FixResult(status.key, True, "ok", "", status)

    monkeypatch.setattr(prereq, "fix_prerequisite", fixer)
    result = CliRunner().invoke(prereq_cli.prerequisites_command, ["--fix", "--yes"])
    assert fixed == ["psmux"]
    assert "Fixing psmux" in result.output


def test_cli_table_lists_columns(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_checks(monkeypatch, outdated=False)
    result = CliRunner().invoke(prereq_cli.prerequisites_command, [])
    assert result.exit_code == 0
    assert result.output.splitlines()[0].split()[:3] == ["item", "status", "version"]


@pytest.mark.windows_only
def test_prerequisites_command_registered_on_cli() -> None:
    from omnigent import cli as cli_module
    from omnigent._fork import patches

    patches.apply_to(cli_module, "omnigent.cli")
    assert "prerequisites" in cli_module.cli.commands


def test_prerequisites_command_is_windows_only() -> None:
    from types import SimpleNamespace

    import click

    from omnigent._fork import windows_prerequisites as topic

    group = click.Group()
    assert topic._prerequisites_command(None, SimpleNamespace(IS_WINDOWS=False, cli=group)) is None
    assert "prerequisites" not in group.commands
    topic._prerequisites_command(None, SimpleNamespace(IS_WINDOWS=True, cli=group))
    assert "prerequisites" in group.commands


def test_host_start_notice_logged_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[int] = []

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(1)
        return subprocess.CompletedProcess(argv, 0, "psmux 3.3.8", "")

    monkeypatch.setattr(psmux_module.subprocess, "run", fake_run)
    psmux_module.warn_if_psmux_outdated.cache_clear()
    try:
        with caplog.at_level(logging.WARNING, logger=psmux_module.logger.name):
            psmux_module.warn_if_psmux_outdated()
            psmux_module.warn_if_psmux_outdated()
    finally:
        psmux_module.warn_if_psmux_outdated.cache_clear()
    assert len(calls) == 1
    assert caplog.text.count("omni prerequisites --fix") == 1
    assert "psmux 3.3.8 < 3.4.0" in caplog.text


@pytest.mark.windows_only
def test_resolver_ignores_an_executable_planted_in_the_cwd(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    planted = tmp_path / "winget.exe"
    planted.write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", r"C:\elsewhere")

    assert prereq._which("winget") is None
    assert prereq._resolve_executable(("winget", "x")) == ["winget", "x"]


@pytest.mark.windows_only
def test_resolver_finds_the_path_copy_behind_a_planted_one(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    workdir, bindir = tmp_path / "work", tmp_path / "bin"
    workdir.mkdir()
    bindir.mkdir()
    (workdir / "winget.exe").write_bytes(b"")
    (bindir / "winget.exe").write_bytes(b"")
    monkeypatch.chdir(workdir)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)

    found = prereq._which("winget")

    assert found is not None
    assert Path(found).parent == bindir
    assert "NoDefaultCurrentDirectoryInExePath" not in os.environ
