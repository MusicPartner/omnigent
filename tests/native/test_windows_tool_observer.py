"""Tool-observer hook settings keep POSIX output and honor Windows/formatter layers."""

from __future__ import annotations

import http.server
import json
import shlex
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from omnigent.inner import codex_windows_env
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

    module = "omnigent.harnesses.claude_native.hook"
    settings = tool_observer_hook.hook_settings(tmp_path, "C:\\py\\python.exe", module)

    assert settings["command"] == subprocess.list2cmdline(
        [
            "C:/py/python.exe",
            "-I",
            "-m",
            module,
            "observe-tool",
            "--bridge-dir",
            str(tmp_path).replace("\\", "/"),
        ]
    )
    assert settings["type"] == "command"
    assert settings["timeout"] == 3


@pytest.mark.windows_only(reason="runs the hook line through the shells Codex uses")
@pytest.mark.parametrize("shell", ["powershell", "pwsh"])
def test_the_codex_observer_starts_from_a_folder_with_a_space(tmp_path: Path, shell: str) -> None:
    if shutil.which(shell) is None:
        pytest.skip(f"{shell} is not installed")
    program_dir = tmp_path / "Omnigent CLI"
    program_dir.mkdir()
    marker = tmp_path / "marker.txt"
    program = program_dir / "python.cmd"
    program.write_text(f'@echo %* > "{marker}"\r\n', encoding="ascii")

    line = str(tool_observer_hook.hook_settings(tmp_path, str(program), _MODULE)["command"])
    result = subprocess.run(
        [shell, "-NoProfile", "-Command", line], capture_output=True, text=True, timeout=60
    )

    assert result.returncode == 0, f"{line}\n{result.stderr}"
    assert marker.read_text(encoding="ascii").startswith(f"-X utf8 -I -m {_MODULE} observe-tool ")


def test_the_codex_observer_is_formatted_like_the_codex_policy_hook(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)
    monkeypatch.setattr(codex_windows_env, "_short_path", lambda path: None)

    settings = tool_observer_hook.hook_settings(tmp_path, "C:\\a b\\python.exe", _MODULE)

    assert str(settings["command"]).startswith("& 'C:/a b/python.exe' '-X' 'utf8' '-I' '-m' ")


@pytest.mark.windows_only(reason="runs the hook line through the shells Codex uses")
def test_the_codex_observer_preserves_utf8_characters_outside_cp1252(tmp_path: Path) -> None:
    received: list[dict[str, object]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            received.append(json.loads(body.decode("utf-8")))
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        (tmp_path / "tool_relay.json").write_text(
            json.dumps({"url": f"http://127.0.0.1:{server.server_address[1]}", "token": "t"}),
            encoding="utf-8",
        )
        line = str(tool_observer_hook.hook_settings(tmp_path, sys.executable, _MODULE)["command"])
        payload = {
            "hook_event_name": "PostToolUse",
            "tool_name": "shell",
            "tool_input": {"command": "echo \u010d"},
        }
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", line],
            input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            capture_output=True,
            timeout=60,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert received == [payload]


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
