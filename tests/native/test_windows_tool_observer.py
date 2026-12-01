"""Tool-observer hook settings keep POSIX output and honor Windows/formatter layers."""

from __future__ import annotations

import shlex
import subprocess
from pathlib import Path

import pytest

from omnigent.native import shell as native_shell
from omnigent.native import tool_observer_hook, windows_tool_observer

_MODULE = "omnigent.harnesses.codex_native.hook"


def test_posix_settings_delegate_to_upstream_unchanged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(native_shell, "IS_WINDOWS", False)
    calls: list[tuple[object, ...]] = []

    def upstream(*args: object, **kwargs: object) -> dict[str, object]:
        calls.append((args, kwargs))
        return {"type": "command", "command": "upstream", "timeout": 9}

    wrapped = windows_tool_observer.with_command_formatter(upstream)

    assert wrapped(tmp_path, "/usr/bin/python", _MODULE, wrap_python=str) == upstream(
        tmp_path, "/usr/bin/python", _MODULE, wrap_python=str
    )
    assert calls[0] == ((tmp_path, "/usr/bin/python", _MODULE), {"wrap_python": str})

    command = str(
        tool_observer_hook.hook_settings(tmp_path, "/usr/bin/python", _MODULE)["command"]
    )
    python_argv = shlex.join(
        ["/usr/bin/python", "-I", "-m", _MODULE, "observe-tool", "--bridge-dir", str(tmp_path)]
    )
    assert command.endswith(f"exec {python_argv}")


def test_windows_settings_use_windows_quoting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)

    settings = tool_observer_hook.hook_settings(tmp_path, "C:\\py\\python.exe", _MODULE)

    assert settings["command"] == subprocess.list2cmdline(
        [
            "C:/py/python.exe",
            "-I",
            "-m",
            _MODULE,
            "observe-tool",
            "--bridge-dir",
            str(tmp_path).replace("\\", "/"),
        ]
    )
    assert settings["type"] == "command"
    assert settings["timeout"] == 3


def test_command_formatter_overrides_transport(tmp_path: Path) -> None:
    seen: list[list[str]] = []

    def formatter(parts: list[str]) -> dict[str, object]:
        seen.append(parts)
        return {"type": "argv", "argv": parts}

    settings = tool_observer_hook.hook_settings(
        tmp_path, "python", _MODULE, command_formatter=formatter
    )

    assert settings == {"type": "argv", "argv": seen[0], "timeout": 3}
    assert seen[0][-2:] == ["--bridge-dir", str(tmp_path)]


def test_posix_forwards_upstream_kwargs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(native_shell, "IS_WINDOWS", False)
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def upstream(*args: object, **kwargs: object) -> dict[str, object]:
        calls.append((args, kwargs))
        return {"type": "command", "command": "upstream"}

    hook_settings = windows_tool_observer.with_command_formatter(upstream)
    settings = hook_settings(tmp_path, "python", _MODULE, wrap_python=lambda c: c)

    assert settings == {"type": "command", "command": "upstream"}
    assert calls[0][0] == (tmp_path, "python", _MODULE)
    assert set(calls[0][1]) == {"wrap_python"}


def test_formatter_path_ignores_upstream_kwargs(tmp_path: Path) -> None:
    def upstream(*args: object, **kwargs: object) -> dict[str, object]:
        raise AssertionError("upstream must not be called when a formatter is given")

    def formatter(parts: list[str]) -> dict[str, object]:
        return {"type": "argv", "argv": parts}

    hook_settings = windows_tool_observer.with_command_formatter(upstream)
    settings = hook_settings(
        tmp_path,
        "python",
        _MODULE,
        command_formatter=formatter,
        wrap_python=lambda c: c,
    )

    assert settings["type"] == "argv"
    assert settings["timeout"] == 3
