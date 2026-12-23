"""Codex hook commands start the windowless interpreter, so a tool call opens no console."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from omnigent.harnesses.codex_native import app_server
from omnigent.inner import codex_windows_env
from omnigent.native import shell as native_shell
from omnigent.native import windows_tool_observer
from omnigent.native.windows_python import windowless_python

_MODULE = "omnigent.harnesses.codex_native.hook_windows"
# A hook as Codex runs it: JSON on stdin, the decision on stdout.
_PROBE = (
    "import ctypes, json, sys\n"
    "console = ctypes.windll.kernel32.GetConsoleWindow()\n"
    "sys.stdout.write(json.dumps({'console': console, 'echo': json.load(sys.stdin)}))\n"
)


def _interpreters(directory: Path, *names: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        (directory / name).touch()
    return directory / "python.exe"


@pytest.mark.parametrize(
    ("present", "given", "expected"),
    [
        (("python.exe", "pythonw.exe"), "python.exe", "pythonw.exe"),
        (("python.exe",), "python.exe", "python.exe"),
        (("python3", "pythonw.exe"), "python3", "python3"),
    ],
    ids=["swapped", "no-pythonw", "other-name"],
)
def test_windowless_python_picks_the_sibling_only_when_it_exists(
    tmp_path: Path, present: tuple[str, ...], given: str, expected: str
) -> None:
    _interpreters(tmp_path, *present)

    assert windowless_python(str(tmp_path / given)) == str(tmp_path / expected)


def test_the_codex_hook_line_runs_pythonw(tmp_path: Path) -> None:
    python = _interpreters(tmp_path, "python.exe", "pythonw.exe")

    line = codex_windows_env.codex_hook_command_line([str(python), "-I", "-m", _MODULE])

    assert "pythonw.exe -I -m " in line
    assert "python.exe" not in line


def test_the_windows_policy_hook_command_runs_pythonw(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)
    python = _interpreters(tmp_path, "python.exe", "pythonw.exe")

    command = app_server._codex_policy_hook_command(tmp_path, str(python))

    assert command == codex_windows_env.windows_hook_command(
        str(python), _MODULE, "evaluate-policy", tmp_path
    )
    assert "pythonw.exe -X utf8 -I -m " in command
    assert "python.exe" not in command


def test_the_windows_observer_hook_runs_pythonw_unless_the_harness_formats_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)
    python = _interpreters(tmp_path, "python.exe", "pythonw.exe")
    hook_settings = windows_tool_observer.with_command_formatter(lambda *args, **kwargs: {})

    plain = hook_settings(tmp_path, str(python), _MODULE)
    formatted = hook_settings(
        tmp_path, str(python), _MODULE, command_formatter=lambda parts: {"argv": parts}
    )

    assert "pythonw.exe -I -m " in str(plain["command"])
    assert formatted["argv"] == [
        str(python),
        "-I",
        "-m",
        _MODULE,
        "observe-tool",
        "--bridge-dir",
        str(tmp_path),
    ]


@pytest.mark.windows_only(reason="starts the windowless interpreter through cmd.exe as Codex does")
def test_the_windowless_hook_reads_stdin_and_answers_on_stdout(tmp_path: Path) -> None:
    if windowless_python(sys.executable) == sys.executable:
        pytest.skip("this interpreter has no pythonw.exe beside it")
    probe = tmp_path / "probe.py"
    probe.write_text(_PROBE, encoding="utf-8")
    line = codex_windows_env.codex_hook_command_line([sys.executable, str(probe)])
    if line.startswith("& "):
        pytest.skip("without an 8.3 short path the hook line is PowerShell-only (Codex hooks)")
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash"}

    result = subprocess.run(
        ["cmd.exe", "/Q", "/D", "/C", line],
        input=json.dumps(payload).encode(),
        capture_output=True,
        timeout=60,
        check=True,
    )

    assert json.loads(result.stdout) == {"console": 0, "echo": payload}
