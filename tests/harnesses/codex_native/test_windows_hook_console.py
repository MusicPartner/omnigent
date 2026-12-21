"""The Codex app-server has a hidden console, so the cmd.exe running each hook opens no window."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from omnigent.harnesses.codex_native.app_server import CodexNativeAppServer
from omnigent.inner import _proc, codex_windows_env, windows_os_text
from omnigent.native.windows_python import windowless_python
from tests.harnesses.codex_native.app_server._support import _test_app_server

_CREATE_NO_WINDOW = 0x0800_0000

# The runner: has no console (pythonw) and starts the app-server the way the fork does.
_RUNNER = """
import asyncio
import subprocess
import sys

from omnigent.inner import _proc, windows_os_text


async def spawn():
    return await asyncio.create_subprocess_exec(
        *sys.argv[1:],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **_proc.spawn_kwargs(),
    )


async def main():
    process = await windows_os_text.wrap_no_window_async(spawn)()
    await process.wait()


asyncio.run(main())
"""
# The app-server: records its own console, then runs the hook line as Codex does.
_APP_SERVER = """
import ctypes
import json
import subprocess
import sys

hook_line, result = sys.argv[1:3]
console = ctypes.windll.kernel32.GetConsoleWindow()
visible = bool(console and ctypes.windll.user32.IsWindowVisible(console))
hook = subprocess.run(
    ["cmd.exe", "/Q", "/D", "/C", hook_line],
    input=b'{"tool_name": "Bash"}',
    capture_output=True,
    timeout=60,
)
with open(result, "w", encoding="utf-8") as out:
    json.dump({"visible": visible, "rc": hook.returncode, "out": hook.stdout.decode()}, out)
"""
# The hook: JSON on stdin, the decision on stdout, exit status 0.
_HOOK = """
import json
import sys

sys.stdout.write(json.dumps({"decision": "allow", "echo": json.load(sys.stdin)}))
"""


async def test_the_app_server_spawns_with_its_own_hidden_console(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnigent.harnesses.codex_native import app_server as codex_native_app_server

    spawned: dict[str, object] = {}

    async def _fake_create_subprocess_exec(*args: object, **kwargs: object) -> object:
        spawned.update(kwargs)
        stderr = asyncio.StreamReader()
        stderr.feed_eof()
        return type("Process", (), {"pid": 1, "returncode": None, "stderr": stderr})()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_create_subprocess_exec)
    monkeypatch.setattr(
        codex_native_app_server, "acquire_codex_native_process_owner_lock", lambda: None
    )
    workspace = tmp_path / "work"
    workspace.mkdir()
    server = _test_app_server(tmp_path, tmp_path / "codex-home", tmp_path / "bridge", workspace)

    await CodexNativeAppServer._spawn_app_server_process(server, "unix:///tmp/codex.sock")
    if server.stderr_task is not None:
        await server.stderr_task

    expected = _proc.spawn_kwargs().get("creationflags")
    if expected is None:
        # POSIX: the wrapper adds nothing; the process group comes from the session.
        assert "creationflags" not in spawned
    else:
        assert spawned["creationflags"] == expected | _CREATE_NO_WINDOW


def test_a_wrapped_spawn_adds_the_hidden_console_only_while_it_runs() -> None:
    seen: list[int] = []
    patched = windows_os_text.wrap_spawn_kwargs(lambda: {"creationflags": 0x200})

    async def spawn() -> None:
        seen.append(patched()["creationflags"])

    async def run() -> None:
        await windows_os_text.wrap_no_window_async(spawn)()
        seen.append(patched()["creationflags"])

    asyncio.run(run())

    assert seen == [0x200 | windows_os_text._CREATE_NO_WINDOW, 0x200]


@pytest.mark.windows_only(reason="starts console programs from a parent that has no console")
def test_a_hook_runs_under_a_hidden_console_when_the_runner_has_none(tmp_path: Path) -> None:
    runner_python = windowless_python(sys.executable)
    if runner_python == sys.executable:
        pytest.skip("this interpreter has no pythonw.exe beside it")
    hook = tmp_path / "hook.py"
    hook.write_text(_HOOK, encoding="utf-8")
    app_server = tmp_path / "app_server.py"
    app_server.write_text(_APP_SERVER, encoding="utf-8")
    runner = tmp_path / "runner.py"
    runner.write_text(_RUNNER, encoding="utf-8")
    result = tmp_path / "result.json"
    hook_line = codex_windows_env.codex_hook_command_line([sys.executable, str(hook)])
    if hook_line.startswith("& "):
        pytest.skip("without an 8.3 short path the hook line is PowerShell-only (Codex hooks)")

    subprocess.run(
        [runner_python, str(runner), sys.executable, str(app_server), hook_line, str(result)],
        check=True,
        timeout=120,
    )

    assert json.loads(result.read_text(encoding="utf-8")) == {
        "visible": False,
        "rc": 0,
        "out": json.dumps({"decision": "allow", "echo": {"tool_name": "Bash"}}),
    }
