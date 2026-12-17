"""Fork harness CLI install, discovery and probe hygiene (W-224, W-228)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from omnigent import _platform
from omnigent.onboarding import fork_harness_cli as fork
from omnigent.onboarding import harness_install


def _set_windows(monkeypatch: pytest.MonkeyPatch, value: bool) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", value)


# --- installer choice -------------------------------------------------------


def test_claude_uses_powershell_installer_on_windows(monkeypatch):
    _set_windows(monkeypatch, True)
    argv = harness_install.harness_install_command("anthropic")
    assert argv[:6] == [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
    ]
    assert argv[6] == "irm https://claude.ai/install.ps1 | iex"


def test_hermes_uses_powershell_installer_on_windows(monkeypatch):
    _set_windows(monkeypatch, True)
    argv = harness_install.harness_install_command("hermes")
    assert argv[0] == "powershell.exe"
    assert argv[-1].endswith("install.ps1 | iex")


def test_curl_installer_kept_on_posix(monkeypatch):
    _set_windows(monkeypatch, False)
    assert harness_install.harness_install_command("anthropic")[:2] == ["bash", "-c"]


def test_cli_without_windows_installer_keeps_current_command(monkeypatch):
    _set_windows(monkeypatch, True)
    assert harness_install.harness_install_command("devin")[:2] == ["bash", "-c"]


def test_opencode_installs_through_powershell_not_bash_on_windows(monkeypatch):
    """A bare ``bash`` on Windows is the WSL launcher, which installs out of the host's reach."""
    _set_windows(monkeypatch, True)
    argv = harness_install.harness_install_command(harness_install.OPENCODE_KEY)
    assert argv[0] == "powershell.exe"
    assert f"npm install -g {harness_install._OPENCODE_PACKAGE}" in argv[-1]
    _set_windows(monkeypatch, False)
    argv = harness_install.harness_install_command(harness_install.OPENCODE_KEY)
    assert argv == ["bash", "-c", harness_install._OPENCODE_INSTALL_SCRIPT]


def _run_opencode_installer(
    tmp_path: Path, monkeypatch, *, v1_installed: bool, npm_present: bool = True
):
    """Run the Windows OpenCode installer against a fake ``npm.cmd`` that logs its calls."""
    calls = tmp_path / "npm-calls.log"
    ls_exit = 0 if v1_installed else 1
    if npm_present:
        (tmp_path / "npm.cmd").write_text(
            f'@>>"{calls}" echo %*\r\n@if "%1"=="ls" exit /b {ls_exit}\r\n@exit /b 0\r\n',
            encoding="utf-8",
        )
    _set_windows(monkeypatch, True)
    argv = harness_install.harness_install_command(harness_install.OPENCODE_KEY)
    system_root = Path(os.environ["SYSTEMROOT"])
    path = os.pathsep.join(
        [
            str(tmp_path),
            str(system_root / "System32"),
            str(system_root / "System32/WindowsPowerShell/v1.0"),
        ]
    )
    result = subprocess.run(
        argv, capture_output=True, text=True, env={**os.environ, "PATH": path}, timeout=60
    )
    logged = calls.read_text().splitlines() if calls.exists() else []
    return result, logged


@pytest.mark.windows_only
def test_windows_opencode_installer_refuses_while_v1_owns_the_binary(tmp_path, monkeypatch):
    result, logged = _run_opencode_installer(tmp_path, monkeypatch, v1_installed=True)
    assert result.returncode == 1
    assert "omnigent-setup: OpenCode 1.x (opencode-ai) is installed" in result.stderr
    assert logged == ["ls -g opencode-ai --depth=0"]


@pytest.mark.windows_only
def test_windows_opencode_installer_installs_the_pinned_package(tmp_path, monkeypatch):
    result, logged = _run_opencode_installer(tmp_path, monkeypatch, v1_installed=False)
    assert result.returncode == 0, result.stderr
    assert logged == [
        "ls -g opencode-ai --depth=0",
        f"install -g {harness_install._OPENCODE_PACKAGE}",
    ]


@pytest.mark.windows_only
def test_windows_opencode_installer_names_a_missing_npm(tmp_path, monkeypatch):
    result, _ = _run_opencode_installer(
        tmp_path, monkeypatch, v1_installed=False, npm_present=False
    )
    assert result.returncode == 1
    assert "omnigent-setup: npm is not available" in result.stderr


def test_npm_install_command_unchanged_on_windows(monkeypatch):
    _set_windows(monkeypatch, True)
    assert harness_install.harness_install_command("openai") == [
        "npm",
        "install",
        "-g",
        "@openai/codex",
    ]


def test_install_skipped_when_cli_already_usable_on_windows(monkeypatch):
    _set_windows(monkeypatch, True)
    monkeypatch.setattr(harness_install, "harness_cli_installed", lambda key: True)

    def boom(*args, **kwargs):
        raise AssertionError("installer must not run")

    monkeypatch.setattr(harness_install, "_run_installer", boom)
    assert harness_install.try_install_harness_cli("anthropic") == (True, None)


def test_install_runs_when_cli_missing_on_windows(monkeypatch):
    _set_windows(monkeypatch, True)
    monkeypatch.setattr(harness_install, "harness_cli_installed", lambda key: False)
    ran: list[list[str]] = []

    def fake_run(cmd, *, timeout):
        ran.append(cmd)
        return 1, ""

    monkeypatch.setattr(harness_install, "_run_installer", fake_run)
    monkeypatch.setattr(harness_install.shutil, "which", lambda name: name)
    monkeypatch.setattr(harness_install, "resolve_cli_binary", lambda name: None)
    result = harness_install.try_install_harness_cli("anthropic")
    assert ran and ran[0][0] == "powershell.exe"
    assert result.installed is False


def test_update_runs_the_installer_on_a_working_cli_on_windows(monkeypatch):
    _set_windows(monkeypatch, True)
    monkeypatch.setattr(harness_install, "harness_cli_installed", lambda *args, **kwargs: True)
    ran: list[list[str]] = []

    def fake_run(cmd, *, timeout):
        ran.append(cmd)
        return 1, ""

    monkeypatch.setattr(harness_install, "_run_installer", fake_run)
    monkeypatch.setattr(harness_install.shutil, "which", lambda name: name)
    harness_install.try_install_harness_cli("anthropic", previous_version="2.1.160")
    assert ran, "an update must run the installer even though the CLI already works"


# --- fallback folders -------------------------------------------------------


def test_windows_cli_dirs_cover_vendor_and_npm_folders(tmp_path):
    env = {"APPDATA": str(tmp_path / "Roaming"), "LOCALAPPDATA": str(tmp_path / "Local")}
    dirs = fork.windows_cli_dirs(env, tmp_path / "home")
    assert tmp_path / "home" / ".local" / "bin" in dirs
    assert tmp_path / "Roaming" / "npm" in dirs
    assert tmp_path / "Local" / "hermes" / "bin" in dirs
    # winget links the Copilot CLI here; PATH gains it only after a host restart.
    assert tmp_path / "Local" / "Microsoft" / "WinGet" / "Links" in dirs


def test_windows_cli_dirs_skip_unset_variables(tmp_path):
    assert fork.windows_cli_dirs({}, tmp_path) == (tmp_path / ".local" / "bin",)


def test_fallback_dirs_add_windows_folders_only_on_windows(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    _set_windows(monkeypatch, True)
    assert tmp_path / "Roaming" / "npm" in _platform._cli_fallback_dirs()
    _set_windows(monkeypatch, False)
    assert tmp_path / "Roaming" / "npm" not in _platform._cli_fallback_dirs()


def test_resolve_prefers_runnable_extension_over_npm_shim(monkeypatch, tmp_path):
    npm = tmp_path / "npm"
    npm.mkdir()
    (npm / "codex").write_text("#!/bin/sh\n")
    (npm / "codex.cmd").write_text("@echo off\n")
    _set_windows(monkeypatch, True)
    monkeypatch.setenv("PATHEXT", ".EXE;.CMD")
    monkeypatch.setattr(_platform, "_cli_fallback_dirs", lambda: (npm,))
    resolved = _platform.resolve_cli_binary("codex", which=lambda name: None)
    assert resolved is not None and Path(resolved).name == "codex.cmd"


def test_resolve_finds_exe_that_the_bare_name_misses(monkeypatch, tmp_path):
    (tmp_path / "claude.exe").write_text("")
    _set_windows(monkeypatch, True)
    monkeypatch.setenv("PATHEXT", ".EXE;.CMD")
    monkeypatch.setattr(_platform, "_cli_fallback_dirs", lambda: (tmp_path,))
    resolved = _platform.resolve_cli_binary("claude", which=lambda name: None)
    assert resolved is not None and Path(resolved).name == "claude.exe"


# --- probe timeout ----------------------------------------------------------


def test_probe_timeout_env_name():
    assert fork.probe_timeout_env_name("/x/claude.exe") == "OMNIGENT_CLAUDE_PROBE_TIMEOUT_S"
    assert fork.probe_timeout_env_name("cursor-agent") == "OMNIGENT_CURSOR_AGENT_PROBE_TIMEOUT_S"


def test_probe_timeout_override_and_default():
    assert fork.probe_timeout("claude", 10.0, {}) == 10.0
    assert fork.probe_timeout("claude", 10.0, {"OMNIGENT_CLAUDE_PROBE_TIMEOUT_S": "45"}) == 45.0


@pytest.mark.parametrize("bad", ["abc", "0", "-3"])
def test_probe_timeout_ignores_invalid_values(bad):
    assert fork.probe_timeout("claude", 10.0, {"OMNIGENT_CLAUDE_PROBE_TIMEOUT_S": bad}) == 10.0


# --- run_isolated wrapper ---------------------------------------------------


def _completed(rc: int, out: str = "", err: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["x"], rc, out, err)


def test_wrapper_applies_timeout_override_and_mise_offline(monkeypatch):
    seen: dict = {}

    def original(args, *, timeout=None, **kwargs):
        seen.update(timeout=timeout, env=kwargs["env"])
        return _completed(0, "1.0.0")

    monkeypatch.setenv("OMNIGENT_CODEX_PROBE_TIMEOUT_S", "99")
    monkeypatch.delenv("MISE_OFFLINE", raising=False)
    wrapped = fork.wrap_run_isolated(original, None)
    wrapped(["codex", "--version"], timeout=10.0)
    assert seen["timeout"] == 99.0
    assert seen["env"]["MISE_OFFLINE"] == "1"


def test_wrapper_keeps_user_mise_offline_setting(monkeypatch):
    seen: dict = {}

    def original(args, *, timeout=None, **kwargs):
        seen["env"] = kwargs["env"]
        return _completed(0)

    monkeypatch.setenv("MISE_OFFLINE", "0")
    fork.wrap_run_isolated(original, None)(["codex", "--version"], timeout=1)
    assert seen["env"]["MISE_OFFLINE"] == "0"


# --- not recognized ---------------------------------------------------------


def test_is_command_not_recognized():
    assert fork.is_command_not_recognized(9009, "")
    text = "'foo' is not recognized as an internal or external command,"
    assert fork.is_command_not_recognized(1, text)
    assert not fork.is_command_not_recognized(1, "boom")


def test_wrapper_reports_9009_as_missing_binary_on_windows(monkeypatch):
    _set_windows(monkeypatch, True)
    wrapped = fork.wrap_run_isolated(lambda args, **kw: _completed(9009), None)
    with pytest.raises(FileNotFoundError):
        wrapped(["claude", "--version"], timeout=1)


def test_wrapper_ignores_9009_off_windows(monkeypatch):
    _set_windows(monkeypatch, False)
    wrapped = fork.wrap_run_isolated(lambda args, **kw: _completed(9009), None)
    assert wrapped(["claude", "--version"], timeout=1).returncode == 9009


def test_version_probe_treats_9009_as_unavailable(monkeypatch, tmp_path):
    _set_windows(monkeypatch, True)
    binary = tmp_path / "claude.exe"
    binary.write_text("")
    spec = harness_install.harness_install_spec("anthropic")
    monkeypatch.setattr(
        harness_install,
        "run_isolated",
        fork.wrap_run_isolated(lambda *a, **k: _completed(9009), None),
    )
    assert harness_install._harness_cli_version_string(spec, str(binary)) is None
