"""Stop a simulated host on Windows, which has no process groups for the load test to signal."""

from __future__ import annotations

import contextlib
import os
import subprocess

import psutil


def stop_windows_host(proc: subprocess.Popen[bytes] | None, workspace: str) -> None:
    """Terminate a host's process tree and the terminal servers started for *workspace*.

    Leaves *proc* reaped, so the POSIX signalling that follows is skipped. Does
    nothing where process groups exist, or when the host already exited.
    """
    if hasattr(os, "killpg") or proc is None or proc.poll() is not None:
        return
    _terminate_tree(proc.pid)
    # psmux terminal servers run detached from the host tree; stop this host's too.
    _terminate_matching(workspace)
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _terminate_tree(pid: int, timeout: float = 15.0) -> None:
    """Terminate *pid* and its descendants (runners, terminal servers), then kill stragglers."""
    try:
        root = psutil.Process(pid)
        processes = [*root.children(recursive=True), root]
    except psutil.NoSuchProcess:
        return
    for process in processes:
        with contextlib.suppress(psutil.NoSuchProcess):
            process.terminate()
    _gone, alive = psutil.wait_procs(processes, timeout=timeout)
    for process in alive:
        with contextlib.suppress(psutil.NoSuchProcess):
            process.kill()


def _terminate_matching(marker: str) -> None:
    """Terminate every process whose command line mentions *marker*, with its descendants."""
    for process in psutil.process_iter(["cmdline"]):
        try:
            cmdline = " ".join(process.info["cmdline"] or [])
        except (psutil.Error, OSError):
            continue
        if marker in cmdline:
            _terminate_tree(process.pid, timeout=5.0)
