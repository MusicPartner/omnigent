"""Windows-only: finish removing Codex bridge directories a dying codex still holds open."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import os
import shutil
import stat
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from omnigent._platform import IS_WINDOWS

_logger = logging.getLogger(__name__)

RETRY_SECONDS = 10.0
_FIRST_DELAY = 0.1
_MAX_DELAY = 1.0


def _clear_read_only_and_retry(function: Callable[[str], Any], path: str, _error: object) -> None:
    os.chmod(path, stat.S_IWRITE)
    function(path)


def _remove(target: Path) -> None:
    """Remove *target*; nested links are unlinked, never followed."""
    if target.is_junction():
        os.rmdir(target)
        return
    if target.is_symlink():
        target.unlink()
        return
    shutil.rmtree(target, onexc=_clear_read_only_and_retry)


async def remove_with_retries(targets: list[Path], *, timeout: float | None = None) -> list[Path]:
    """Retry removing *targets* until gone or *timeout* passes; return those that remain."""
    pending = [target for target in targets if target.exists() or target.is_symlink()]
    deadline = time.monotonic() + (RETRY_SECONDS if timeout is None else timeout)
    delay = _FIRST_DELAY
    while pending:
        remaining: list[Path] = []
        for target in pending:
            try:
                await asyncio.to_thread(_remove, target)
            except FileNotFoundError:
                continue
            except OSError:
                remaining.append(target)
        pending = remaining
        if not pending or time.monotonic() >= deadline:
            break
        await asyncio.sleep(min(delay, max(0.0, deadline - time.monotonic())))
        delay = min(delay * 2, _MAX_DELAY)
    return pending


def _prune_login_keys() -> None:
    from omnigent.inner.codex_windows_mcp_login import prune_shared_mcp_logins

    with contextlib.suppress(Exception):
        prune_shared_mcp_logins()


def wrap_delete_native_bridge_dirs(
    original: Callable[..., Awaitable[None]], module: Any
) -> Callable[..., Awaitable[None]]:
    """After the upstream delete, retry the Codex bridge dirs a live process still holds."""

    @functools.wraps(original)
    async def delete(*, server_client: Any, session_id: str) -> None:
        if not IS_WINDOWS:
            await original(server_client=server_client, session_id=session_id)
            return
        from omnigent.harnesses.codex_native.bridge import (
            CODEX_NATIVE_BRIDGE_ID_LABEL_KEY,
            bridge_dir_for_bridge_id,
        )

        labels: dict[str, str] = {}
        if server_client is not None:
            with contextlib.suppress(Exception):
                labels = await module._session_labels_for_runner_spawn(
                    server_client=server_client, session_id=session_id
                )
        targets = list(
            dict.fromkeys(
                bridge_dir_for_bridge_id(bridge_id)
                for bridge_id in (
                    labels.get(CODEX_NATIVE_BRIDGE_ID_LABEL_KEY) or session_id,
                    session_id,
                )
            )
        )
        await original(server_client=server_client, session_id=session_id)
        left = await remove_with_retries(targets)
        for target in left:
            _logger.warning(
                "Could not remove Codex bridge directory %s for session %s; it is still in use",
                target,
                session_id,
            )
        _prune_login_keys()

    return delete
