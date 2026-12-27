"""Find and stop what a test run's own servers and runners left running on Windows."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

import psutil

from omnigent.testing.process_reaper import _is_pytest_process


def stop_processes_of(folder: Path, *, since: float) -> list[str]:
    """Stop the processes started after ``since`` that keep their Omnigent data below ``folder``.

    The session's own data folder has upstream's reaper; this is for a test that gives its
    server a data folder of its own. Returns the names of the stopped processes.
    """
    inside = os.path.normcase(os.path.join(folder, ""))
    found: dict[psutil.Process, str] = {}
    for process in psutil.process_iter():
        with contextlib.suppress(psutil.Error, OSError):
            if process.pid == os.getpid() or process.create_time() < since - 1:
                continue
            data = process.environ().get("OMNIGENT_DATA_DIR", "")
            if os.path.normcase(data).startswith(inside):
                if not _is_pytest_process(process.cmdline()):
                    found[process] = f"{process.name()} ({process.pid})"
    for process in found:
        with contextlib.suppress(psutil.Error, OSError):
            process.kill()
    psutil.wait_procs(list(found), timeout=5)
    return list(found.values())
