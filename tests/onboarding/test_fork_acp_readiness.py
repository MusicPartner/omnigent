"""Fork tests: readiness, launch check and version of any configured ACP agent.

The agents are real programs in a folder on ``PATH`` and the config is a real file, so the
installed readiness map, the host's periodic check and the version report run unchanged.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import psutil
import pytest
import yaml

from omnigent import _platform
from omnigent._fork import patches
from omnigent.host import connect
from omnigent.onboarding import (
    fork_acp_readiness,
    fork_copilot_install,
    harness_install,
    harness_readiness,
    harness_report,
)
from tests._helpers.polling import poll_until

patches.install()

_PRINTS_A_VERSION = "print('example-agent 4.5.6')"


@pytest.fixture(autouse=True)
def bin_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The only folder programs are found in; its name has a space."""
    folder = tmp_path / "my agents"
    folder.mkdir()
    monkeypatch.setenv("PATH", str(folder))
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(_platform, "_cli_fallback_dirs", tuple)
    monkeypatch.setattr(fork_acp_readiness, "_logged", None)
    connect._invalidate_quick_probe_cache()
    return folder


def _install(folder: Path, name: str, source: str = _PRINTS_A_VERSION) -> Path:
    """Put a program that runs Python *source* in *folder*: a ``.cmd`` on Windows."""
    script = folder / f"{name}.py"
    script.write_text(source, encoding="utf-8")
    if os.name == "nt":
        program = folder / f"{name}.cmd"
        program.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    else:
        program = folder / name
        program.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        program.chmod(0o755)
    return program


def _configure(tmp_path: Path, *commands: str, **fields: object) -> None:
    """Write a config with agents named ``Agent 0``, ``Agent 1``, ... for *commands*."""
    agents = [{"name": f"Agent {i}", "command": c, **fields} for i, c in enumerate(commands)]
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"acp": {"agents": agents}}))


def _acp_map() -> dict[str, object]:
    return {
        harness: state
        for harness, state in harness_readiness.configured_harness_map().items()
        if harness.startswith("acp:")
    }


def test_each_agent_is_ready_only_when_its_own_program_is_installed(
    tmp_path: Path, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fork_copilot_install, "offers_copilot_cli", lambda: False)
    program = _install(bin_dir, "example-agent")
    installed = ("example-agent --acp", f'"{program}" --acp', f"'{program}'")
    missing = ("other-agent --acp", f'"{program}x" --acp', '"unbalanced')
    _configure(tmp_path, *installed, *missing)

    states = _acp_map()

    assert states == {
        **{f"acp:agent-{i}": True for i in range(3)},
        **{f"acp:agent-{i}": "binary-missing" for i in range(3, 6)},
    }
    for harness, state in states.items():
        assert harness_readiness.harness_is_configured(harness) is (state is True)
    assert harness_readiness.harness_is_configured("acp:not-in-the-config") is False


def test_vscodes_launcher_is_not_the_program_of_any_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = tmp_path / "copilot-shim"
    launcher.mkdir()
    _install(launcher, "copilot")
    monkeypatch.setenv("PATH", str(launcher))
    _configure(tmp_path, "copilot --acp")

    assert _acp_map()["acp:agent-0"] == "binary-missing"
    assert harness_install.harness_cli_binary("acp:copilot-cli") is None
    assert harness_report.harness_cli_version_probe("acp:copilot-cli") == (False, None)


@pytest.mark.parametrize("installed", [False, True], ids=["missing", "installed"])
def test_the_map_reports_the_built_in_agent_beside_a_configured_one(
    tmp_path: Path, bin_dir: Path, monkeypatch: pytest.MonkeyPatch, installed: bool
) -> None:
    monkeypatch.setattr(fork_copilot_install, "offers_copilot_cli", lambda: True)
    _install(bin_dir, "example-agent")
    if installed:
        _install(bin_dir, "copilot")
    _configure(tmp_path, "example-agent")

    assert _acp_map() == {
        "acp:agent-0": True,
        "acp:copilot-cli": installed or "binary-missing",
    }


@pytest.mark.parametrize("installed", [False, True], ids=["missing", "installed"])
def test_the_periodic_check_starts_no_full_probe_and_no_program(
    tmp_path: Path, bin_dir: Path, monkeypatch: pytest.MonkeyPatch, installed: bool
) -> None:
    for name in ("example-agent", "copilot") if installed else ():
        _install(bin_dir, name)
    monkeypatch.setattr(fork_copilot_install, "offers_copilot_cli", lambda: True)
    _configure(tmp_path, "example-agent --acp")
    started: list[object] = []
    monkeypatch.setattr(harness_install, "run_isolated", lambda args, **_kw: started.append(args))
    published = _acp_map()
    assert set(published.values()) == {installed or "binary-missing"}

    for _ in range(3):
        connect._invalidate_quick_probe_cache()
        assert connect._unavailable_harness_became_ready(published) is False

    assert started == []


def test_an_unreadable_block_is_unconfigured_and_logged_once_per_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(fork_copilot_install, "offers_copilot_cli", lambda: True)
    _configure(tmp_path, "example-agent", omnigent_mcp="yes")

    with caplog.at_level(logging.WARNING, logger=fork_acp_readiness.__name__):
        for _ in range(3):
            assert _acp_map() == {"acp:copilot-cli": False}
            assert harness_readiness.harness_is_configured("acp:copilot-cli") is False
        assert [record.getMessage() for record in caplog.records] == [
            "The ACP agents in the config cannot be read: acp agent omnigent_mcp must be a boolean"
        ]
        _configure(tmp_path, "example-agent", env_passthrough=["TOKEN=example-secret"])
        assert _acp_map() == {"acp:copilot-cli": False}

    assert len(caplog.records) == 2
    assert "example-secret" not in caplog.text


def _report() -> dict[str, harness_report.HarnessReportRow]:
    return {row.harness: row for row in harness_report.build_harness_report()}


def test_the_report_shows_the_version_of_every_configured_agent(
    tmp_path: Path, bin_dir: Path
) -> None:
    _install(bin_dir, "example-agent")
    _install(bin_dir, "copilot", "print('GitHub Copilot CLI 1.2.3.')")
    _configure(tmp_path, "example-agent --acp", "other-agent")

    rows = _report()

    assert (rows["acp:agent-0"].display, rows["acp:agent-0"].installed_version) == (
        "Agent 0",
        "4.5.6",
    )
    assert rows["acp:agent-0"].can_update is False
    assert rows["acp:agent-1"].status == "missing"
    assert rows["acp:copilot-cli"].installed_version == "1.2.3"


def test_a_program_that_ignores_the_version_flag_is_stopped(
    tmp_path: Path, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / "pid"
    _install(
        bin_dir,
        "example-agent",
        "import os, pathlib, time\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
        "time.sleep(120)\n",
    )
    _configure(tmp_path, "example-agent")
    monkeypatch.setattr(harness_install, "READINESS_CLI_PROBE_TIMEOUT_S", 5.0)

    row = _report()["acp:agent-0"]

    assert (row.status, row.installed_version) == ("unknown", None)
    pid = int(pid_file.read_text())
    poll_until(lambda: not psutil.pid_exists(pid), timeout_s=10)
