"""Codex Windows hook commands: POSIX formatting off Windows, shell-neutral lines on Windows."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from omnigent.inner import codex_windows_env
from omnigent.native import shell as native_shell


def test_windows_hook_command_is_none_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_shell, "IS_WINDOWS", False)

    assert (
        codex_windows_env.windows_hook_command(
            "/bin/python", "pkg.hook", "evaluate-policy", Path("/b")
        )
        is None
    )


def test_windows_hook_command_runs_python_in_utf8_isolated_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)

    command = codex_windows_env.windows_hook_command(
        "C:\\Python\\python.exe", "pkg.hook", "evaluate-policy", Path("C:/b")
    )

    assert command == (
        "C:/Python/python.exe -X utf8 -I -m pkg.hook evaluate-policy --bridge-dir C:/b"
    )


def test_a_path_with_a_space_uses_its_short_form(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        codex_windows_env, "_short_path", lambda path: path.replace("Python 3", "PYTHON~1")
    )

    line = codex_windows_env.codex_hook_command_line(["C:\\Python 3\\python.exe", "-I"])

    assert line == "C:/PYTHON~1/python.exe -I"


def test_without_a_short_form_the_powershell_call_operator_is_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(codex_windows_env, "_short_path", lambda path: None)

    line = codex_windows_env.codex_hook_command_line(["C:\\Python 3\\python.exe", "-I"])

    assert line == "& 'C:/Python 3/python.exe' '-I'"


@pytest.mark.windows_only(reason="runs the hook line through the Windows shells")
@pytest.mark.parametrize("shell", ["powershell", "pwsh", "cmd"])
def test_the_hook_line_starts_a_program_in_a_folder_with_a_space(
    tmp_path: Path, shell: str
) -> None:
    if shutil.which(shell) is None:
        pytest.skip(f"{shell} is not installed")
    program_dir = tmp_path / "hook program"
    program_dir.mkdir()
    short = codex_windows_env._short_path(str(program_dir))
    if shell == "cmd" and (short is None or " " in short):
        pytest.skip("without an 8.3 short path the hook line is PowerShell-only (Codex hooks)")
    marker = tmp_path / "marker.txt"
    program = program_dir / "hook.cmd"
    program.write_text(f'@echo %* > "{marker}"\r\n', encoding="ascii")
    line = codex_windows_env.codex_hook_command_line(
        [str(program), "evaluate-policy", "--bridge-dir", str(program_dir)]
    )

    argv = [shell, "/d", "/c", line] if shell == "cmd" else [shell, "-NoProfile", "-Command", line]
    subprocess.run(argv, check=True, capture_output=True, timeout=60)

    assert marker.read_text(encoding="ascii").startswith("evaluate-policy --bridge-dir")
