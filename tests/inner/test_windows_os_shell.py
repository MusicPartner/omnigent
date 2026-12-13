"""Fork tests: the built-in OS shell runs PowerShell on Windows."""

from __future__ import annotations

import types
from pathlib import Path

import pytest

from omnigent import _platform
from omnigent.inner import windows_os_shell
from omnigent.inner.os_env import _shell_argv


def test_native_powershell_prefers_program_files_pwsh(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pwsh = tmp_path / "PowerShell" / "7" / "pwsh.exe"
    pwsh.parent.mkdir(parents=True)
    pwsh.touch()
    monkeypatch.setenv("ProgramW6432", str(tmp_path))

    assert windows_os_shell.native_powershell() == str(pwsh)


def test_native_powershell_skips_a_store_pwsh(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ProgramW6432", str(tmp_path / "none"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "none"))
    store = str(tmp_path / "WindowsApps" / "pwsh.exe")
    found = {"pwsh": store, "powershell": "C:/Windows/powershell.exe"}
    monkeypatch.setattr(windows_os_shell.shutil, "which", found.get)

    assert windows_os_shell.native_powershell() == "C:/Windows/powershell.exe"


@pytest.mark.parametrize(
    ("shell", "expected_tail"),
    [
        (
            "C:/pf/PowerShell/7/pwsh.exe",
            ["-Command", "$PSStyle.OutputRendering = 'PlainText'; ls"],
        ),
        ("C:/Windows/powershell.exe", ["-Command", "ls"]),
    ],
)
def test_powershell_runs_without_profile_or_prompts(shell: str, expected_tail: list[str]) -> None:
    argv = _shell_argv(shell, "ls")

    assert argv[:4] == [shell, "-NoLogo", "-NoProfile", "-NonInteractive"]
    assert argv[4:] == [expected_tail[0], expected_tail[1] + windows_os_shell._EXIT_CODE]


def test_cmd_argv_is_unchanged() -> None:
    assert _shell_argv("C:/Windows/System32/cmd.exe", "dir") == [
        "C:/Windows/System32/cmd.exe",
        "/c",
        "dir",
    ]


@pytest.mark.parametrize(
    ("is_windows", "expected"), [(True, "C:/ps/pwsh.exe"), (False, "cmd.exe")]
)
def test_environment_swaps_cmd_for_powershell_on_windows(
    monkeypatch: pytest.MonkeyPatch, is_windows: bool, expected: str
) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)
    monkeypatch.setattr(windows_os_shell, "native_powershell", lambda: "C:/ps/pwsh.exe")
    seen: list[str] = []
    post_init = windows_os_shell.wrap_post_init(lambda self: seen.append(self.shell_path))

    post_init(types.SimpleNamespace(shell_path="cmd.exe"))

    assert seen == [expected]


@pytest.mark.skipif(not _platform.IS_WINDOWS, reason="runs the real Windows built-in shell")
def test_powershell_command_does_not_see_omnigent_project_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The helper drops omnigent's root from ``PYTHONPATH`` for PowerShell commands too."""
    import asyncio
    import os

    from omnigent.inner.datamodel import OSEnvSandboxSpec, OSEnvSpec
    from omnigent.inner.os_env import _project_root, create_os_environment

    project_entry = "C:/venvs/proj/site-packages"
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(_project_root()), project_entry]))
    os_env = create_os_environment(
        OSEnvSpec(type="caller_process", sandbox=OSEnvSandboxSpec(type="none"))
    )
    assert os_env is not None
    try:
        result = asyncio.run(os_env.shell('Write-Output "PP=$env:PYTHONPATH"'))
    finally:
        os_env.close()

    assert windows_os_shell.native_powershell() is None or result.get("exit_code") == 0
    assert project_entry in result.get("stdout", "")
    assert str(_project_root()) not in result.get("stdout", "")


@pytest.mark.skipif(not _platform.IS_WINDOWS, reason="runs the real Windows PowerShell")
@pytest.mark.parametrize(
    ("command", "exit_code"),
    [("cmd /c exit 7", 7), ("Get-Item does-not-exist", 1), ("cmd /c exit 3; Write-Output x", 0)],
)
def test_powershell_reports_the_exit_code_a_posix_shell_would(
    command: str, exit_code: int
) -> None:
    import subprocess

    shell = windows_os_shell.native_powershell()
    if shell is None:
        pytest.skip("no PowerShell installed")

    assert subprocess.run(_shell_argv(shell, command), capture_output=True).returncode == exit_code


@pytest.mark.parametrize(("windows", "expected"), [(True, None), (False, "/usr/bin/bash")])
def test_helper_shell_lookup_ignores_posix_shells_on_windows(
    monkeypatch: pytest.MonkeyPatch, windows: bool, expected: str | None
) -> None:
    import shutil

    from omnigent.inner import os_env

    monkeypatch.setattr(os_env, "IS_WINDOWS", windows)
    monkeypatch.setattr(shutil, "which", lambda cmd, *_args, **_kwargs: f"/usr/bin/{cmd}")

    # create_os_environment then falls back to COMSPEC instead of a Git-for-Windows bash.
    assert os_env.shutil.which("bash") == expected
    assert os_env.shutil.which("sh") == (None if windows else "/usr/bin/sh")
    assert os_env.shutil.which("git") == "/usr/bin/git"
