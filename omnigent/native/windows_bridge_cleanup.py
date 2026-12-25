"""Windows-only: finish removing Codex bridge directories a dying codex still holds open."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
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
_CODEX_RECORD = "state.json"


def _clear_read_only_and_retry(function: Callable[[str], Any], path: str, _error: object) -> None:
    os.chmod(path, stat.S_IWRITE)
    function(path)


def remove_tree(target: Path) -> None:
    """Remove *target*; nested links are unlinked, never followed."""
    if target.is_junction():
        os.rmdir(target)
        return
    if target.is_symlink():
        target.unlink()
        return
    shutil.rmtree(target, onexc=_clear_read_only_and_retry)


async def remove_with_retries(
    targets: list[Path],
    *,
    timeout: float | None = None,
    remove: Callable[[Path], None] = remove_tree,
) -> list[Path]:
    """Retry removing *targets* until gone or *timeout* passes; return those that remain.

    :param targets: Directories to remove.
    :param timeout: Seconds to keep retrying; ``None`` uses :data:`RETRY_SECONDS`.
    :param remove: Removes one target; an ``OSError`` other than a missing path is retried.
    """
    pending = [target for target in targets if target.exists() or target.is_symlink()]
    deadline = time.monotonic() + (RETRY_SECONDS if timeout is None else timeout)
    delay = _FIRST_DELAY
    while pending:
        remaining: list[Path] = []
        for target in pending:
            try:
                await asyncio.to_thread(remove, target)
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


def _remove_if_still_served(target: Path, session_id: str) -> None:
    """Remove *target* unless its record now names another session.

    The caller has already established that the record named *session_id*, so a
    missing record means the upstream delete removed it and then met a held file.
    An unreadable record raises ``OSError`` and is retried.
    """
    from omnigent.native.native_bridge_common import bridge_dir_preparation_lock

    with bridge_dir_preparation_lock(target):
        try:
            record = json.loads((target / _CODEX_RECORD).read_text(encoding="utf-8"))
        except FileNotFoundError:
            record = None
        except ValueError:
            return
        if record is not None and not (
            isinstance(record, dict) and record.get("session_id") == session_id
        ):
            return
        from omnigent.inner.native_attachments import attachment_cache_dir

        cache_dir = attachment_cache_dir(target)
        remove_tree(target)
        # The upstream delete keeps the cache while the bridge dir remains, so the
        # retry that finally removes the dir owns the cache removal.
        with contextlib.suppress(OSError):
            shutil.rmtree(cache_dir)


def _prune_login_keys() -> None:
    from omnigent.inner.codex_windows_mcp_login import prune_shared_mcp_logins

    with contextlib.suppress(Exception):
        prune_shared_mcp_logins()


def wrap_delete_native_bridge_dirs(
    original: Callable[..., Awaitable[None]], module: Any
) -> Callable[..., Awaitable[None]]:
    """After the upstream delete, retry this session's Codex bridge dirs a process still holds."""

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
        from omnigent.native.native_bridge_common import bridge_serves_session

        own_dir = bridge_dir_for_bridge_id(session_id)
        candidates = dict.fromkeys(
            (
                bridge_dir_for_bridge_id(
                    labels.get(CODEX_NATIVE_BRIDGE_ID_LABEL_KEY) or session_id
                ),
                own_dir,
            )
        )
        # Decide before the upstream delete: it can remove the record and then meet a
        # held file. A labelled dir that serves a /clear successor is not ours to remove.
        targets = [
            directory
            for directory in candidates
            if bridge_serves_session(
                directory, session_id, record=_CODEX_RECORD, own_dirs=(own_dir,)
            )
        ]
        await original(server_client=server_client, session_id=session_id)
        left = await remove_with_retries(
            targets, remove=functools.partial(_remove_if_still_served, session_id=session_id)
        )
        for target in left:
            _logger.warning(
                "Could not remove Codex bridge directory %s for session %s; it is still in use",
                target,
                session_id,
            )
        _prune_login_keys()

    return delete
