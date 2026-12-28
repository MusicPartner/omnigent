"""An attach to a psmux terminal leaves the console as it found it, however it ends."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from omnigent.native.mux import terminal_mux_command

# Runs in a console of its own. The input mode changes once psmux has taken the console over.
_ATTACH = """
import asyncio, contextlib, ctypes, json, msvcrt, os, pathlib, subprocess, sys
from importlib import import_module
from omnigent._fork import patches

harness, ends, socket, output, *mux = sys.argv[1:]
name = f"omnigent.harnesses.{harness}_native.main"
main = import_module(name)
patches.apply_to(main, name)
kernel = ctypes.WinDLL("kernel32")

def modes():
    found = []
    for console in ("CONIN$", "CONOUT$"):
        fd = os.open(console, os.O_RDWR)
        mode = ctypes.c_uint32()
        assert kernel.GetConsoleMode(ctypes.c_void_p(msvcrt.get_osfhandle(fd)), ctypes.byref(mode))
        os.close(fd)
        found.append(mode.value)
    return found

async def attach():
    before = modes()
    attached = asyncio.create_task(main._attach_direct_tmux(pathlib.Path(socket), "main"))
    async with asyncio.timeout(20):
        while modes()[0] == before[0]:
            assert not attached.done(), "the attach ended before it began"
            await asyncio.sleep(0.05)
    await asyncio.sleep(1)
    during = modes()
    if ends == "cancelled":
        attached.cancel()
    else:
        command = {"detached": ["detach-client", "-s"], "exited": ["kill-session", "-t"]}[ends]
        await asyncio.to_thread(subprocess.run, [*mux, *command, "main"], capture_output=True)
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(attached, 30)
    await asyncio.sleep(1)
    return {"before": before, "during": during, "after": modes()}

pathlib.Path(output).write_text(json.dumps(asyncio.run(attach())))
"""


@pytest.mark.skipif(sys.platform != "win32", reason="needs a Windows console")
@pytest.mark.skipif(shutil.which("psmux") is None, reason="psmux not installed")
@pytest.mark.parametrize(
    ("harness", "ends"),
    [
        ("codex", "detached"),
        ("codex", "exited"),
        # A new `omni codex` that fails to start cancels the attach.
        ("codex", "cancelled"),
        ("copilot", "cancelled"),
    ],
)
def test_the_console_is_put_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str, ends: str
) -> None:
    monkeypatch.setenv("PSMUX_DATA_DIR", str(tmp_path / "psmux-data"))
    monkeypatch.setenv("PSMUX_NO_WARM", "1")
    for name in ("TMUX", "TMUX_PANE", "PSMUX_TARGET_SESSION", "PSMUX_TARGET_FULL"):
        monkeypatch.delenv(name, raising=False)
    socket, output, script = (tmp_path / name for name in ("psmux.sock", "modes.json", "a.py"))
    script.write_text(_ATTACH, encoding="utf-8")
    mux = terminal_mux_command(str(socket), windows=True)
    pane = [sys.executable, "-I", "-c", "import time; time.sleep(120)"]
    subprocess.run(
        [*mux, "new-session", "-d", "-s", "main", "--", *pane],
        check=True,
        capture_output=True,
        timeout=30,
    )
    try:
        child = subprocess.run(
            [sys.executable, str(script), harness, ends, str(socket), str(output), *mux],
            # A console without a window.
            creationflags=0x08000000,
            env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[2])},
            timeout=90,
            check=False,
        )
    finally:
        subprocess.run(
            [*mux, "kill-session", "-t", "main"], check=False, capture_output=True, timeout=30
        )
    assert child.returncode == 0
    found = json.loads(output.read_text())
    assert found["during"] != found["before"]
    assert found["after"] == found["before"]
