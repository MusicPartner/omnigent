"""Fork-owned Windows variant of a process manager teardown test.

Windows has no SIGTERM to ignore: the child ignores SIGBREAK instead and is
spawned in its own process group, as the process manager spawns harnesses.
"""

from __future__ import annotations

import asyncio
import sys

import pytest

from omnigent.runtime.harnesses.process_manager import HarnessProcessManager


async def test_release_reaps_term_resistant_process_when_graceful_wait_is_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cancelled graceful wait still force-kills and reaps a real child."""
    from omnigent.runtime.harnesses import process_manager as process_manager_module

    class _Client:
        async def aclose(self) -> None:
            return None

    class _Endpoint:
        def __init__(self) -> None:
            self.cleaned = False

        def cleanup(self) -> None:
            self.cleaned = True

    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        (
            "import signal, sys, time; "
            "signal.signal(getattr(signal, 'SIGBREAK', signal.SIGTERM), signal.SIG_IGN); "
            "sys.stdout.buffer.write(b'ready\\n'); sys.stdout.buffer.flush(); "
            "time.sleep(60)"
        ),
        stdout=asyncio.subprocess.PIPE,
        **process_manager_module._proc.spawn_kwargs(),
    )
    try:
        assert process.stdout is not None
        assert await asyncio.wait_for(process.stdout.readline(), timeout=10.0) == b"ready\n"
    except BaseException:
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    endpoint = _Endpoint()
    transport_closes: list[object] = []
    terminate_started = asyncio.Event()
    real_terminate_tree = process_manager_module._proc.terminate_tree
    real_close_transport = process_manager_module.close_subprocess_transport

    def terminate_tree(target: object) -> None:
        real_terminate_tree(target)  # type: ignore[arg-type]
        terminate_started.set()

    def close_transport(target: object) -> None:
        transport_closes.append(target)
        real_close_transport(target)

    monkeypatch.setattr(process_manager_module._proc, "terminate_tree", terminate_tree)
    monkeypatch.setattr(process_manager_module, "close_subprocess_transport", close_transport)
    manager = object.__new__(HarnessProcessManager)
    manager._entries = {}
    manager._spawn_locks = {"conv_real": asyncio.Lock()}
    manager._registry_lock = asyncio.Lock()
    manager._release_generations = {}
    manager._in_flight_response_ids = {}
    entry = process_manager_module._SubprocessEntry(
        process,
        _Client(),
        endpoint,
        "test",
    )
    manager._entries["conv_real"] = entry
    closing = asyncio.create_task(manager.release("conv_real"))
    try:
        await asyncio.wait_for(terminate_started.wait(), timeout=10.0)
        assert process.returncode is None, "fixture child unexpectedly honored SIGTERM"
        closing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(closing, timeout=10.0)

        assert process.returncode is not None
        assert await asyncio.wait_for(process.wait(), timeout=1.0) == process.returncode
        assert "conv_real" not in manager._entries
        assert transport_closes == [process]
        assert endpoint.cleaned
    finally:
        if not closing.done():
            closing.cancel()
            await asyncio.gather(closing, return_exceptions=True)
        if process.returncode is None:
            process.kill()
            await process.wait()
