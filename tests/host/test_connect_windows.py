"""Windows variants of host connect tests whose upstream versions assume POSIX behavior."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from omnigent.host.frames import HostListDirFrame, decode_host_frame
from tests.host.test_connect import _cleanup_host, _make_host_process


@pytest.mark.skipif(
    not hasattr(os.path, "isjunction"),
    reason="requires os.path.isjunction support",
)
def test_handle_list_dir_skips_unbrowsable_windows_junction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Legacy Windows junctions must not look like selectable directories."""
    blocked = tmp_path / "My Documents"
    blocked.mkdir()
    visible = tmp_path / "Documents"
    visible.mkdir()
    real_scandir = os.scandir

    def _scandir(path: object):
        if Path(path) == blocked:
            raise PermissionError("access denied")
        return real_scandir(path)

    monkeypatch.setattr(os.path, "isjunction", lambda path: Path(path) == blocked)
    monkeypatch.setattr(os, "scandir", _scandir)
    host = _make_host_process()

    result = host._handle_list_dir(HostListDirFrame(request_id="junction", path=str(tmp_path)))

    assert result.status == "ok"
    assert [entry.name for entry in result.entries] == ["Documents"]


async def test_host_recovery_loop_uses_opt_in_and_current_inventory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.host.frames import HostRecoverSessionsFrame

    host = _make_host_process()
    sent = []
    first, second = asyncio.Event(), asyncio.Event()
    inventory = ["surviving"]

    async def send(ws: object, payload: str) -> None:
        sent.append(decode_host_frame(payload))
        (first if len(sent) == 1 else second).set()

    monkeypatch.setattr(host, "_send_text", send)
    monkeypatch.setattr(host, "_alive_runner_ids", lambda: list(inventory))
    monkeypatch.setattr("omnigent.session_recovery.RECOVERY_RETRY_S", 0)
    # The real sweep works on the temp folder of this machine.
    stale_temp_sweeps = "omnigent.host.windows_stale_temp_dirs.run_stale_temp_sweeps"
    monkeypatch.setattr(stale_temp_sweeps, AsyncMock())
    host._recover_interrupted_sessions = False
    # On Windows the loop stays up for its sweeps even when it sends nothing.
    opted_out = asyncio.create_task(host._session_recovery_loop(None))
    await asyncio.wait({opted_out}, timeout=0.2)
    opted_out.cancel()
    await asyncio.gather(opted_out, return_exceptions=True)
    assert sent == []
    host._recover_interrupted_sessions = True
    task = asyncio.create_task(host._session_recovery_loop(None))
    try:
        await asyncio.wait_for(first.wait(), timeout=2)
        inventory.clear()
        await asyncio.wait_for(second.wait(), timeout=2)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        _cleanup_host(host)
    assert all(isinstance(frame, HostRecoverSessionsFrame) for frame in sent)
    assert sent[0].runners == ["surviving"]
    assert sent[-1].runners == []
