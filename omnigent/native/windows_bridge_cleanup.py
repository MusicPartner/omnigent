"""Bridge directories the upstream delete leaves behind.

Copilot's on every platform, and on Windows the Codex ones a dying codex still holds open.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import os
import shutil
import stat
import tempfile
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from omnigent._platform import IS_WINDOWS, stable_user_id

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


def _is_link(folder: Path) -> bool:
    return folder.is_symlink() or folder.is_junction()


def _own_attachments(bridge_dir: Path) -> Path | None:
    """The attachment cache of *bridge_dir*; ``None`` for a link, whose cache is its target's."""
    from omnigent.inner.native_attachments import attachment_cache_dir

    # Worked out before the check: it follows a link that takes the folder's place after it.
    cache_dir = attachment_cache_dir(bridge_dir)
    return None if _is_link(bridge_dir) else cache_dir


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
        cache_dir = _own_attachments(target)
        remove_tree(target)
        # The upstream delete keeps the cache while the bridge dir remains, so the
        # retry that finally removes the dir owns the cache removal.
        if cache_dir is not None:
            shutil.rmtree(cache_dir, ignore_errors=True)


def former_copilot_root() -> Path | None:
    """Where Copilot's bridge folders were before; ``None`` where they still are.

    Also ``None`` behind a link, which would lead a removal somewhere else.
    """
    if not IS_WINDOWS:
        return None
    root = Path(tempfile.gettempdir()) / f"omnigent-{stable_user_id()}" / "copilot-native"
    return None if _is_link(root.parent) or _is_link(root) else root


def former_copilot_folder(bridge_dir: Path) -> Path | None:
    """The folder that an older version gave the session of *bridge_dir*."""
    root = former_copilot_root()
    return root / bridge_dir.name if root else None


def _remove_copilot_bridge_dir(target: Path) -> None:
    """Remove a deleted session's *target* with its attachment cache; a link is only unlinked."""
    from omnigent.harnesses.copilot_native.forwarder import _STATE_FILE
    from omnigent.inner.os_env import _delete_beneath

    if cache_dir := _own_attachments(target):
        # The stale-folder sweep finishes a removal that a held file stopped, but keeps a
        # folder with a read position: a stopped session resumes from it. The folder is held
        # meanwhile, so a link in its place is refused.
        with contextlib.suppress(FileNotFoundError):
            _delete_beneath(target.parent, (target.name,), _STATE_FILE, recursive=False)
        shutil.rmtree(cache_dir, ignore_errors=True)
    remove_tree(target)


def _warn_left(harness: str, left: list[Path], session_id: str) -> None:
    for target in left:
        _logger.warning(
            "Could not remove %s bridge directory %s for session %s; it is still in use",
            harness,
            target,
            session_id,
        )


def _prune_login_keys() -> None:
    from omnigent.inner.codex_windows_mcp_login import prune_shared_mcp_logins

    with contextlib.suppress(Exception):
        prune_shared_mcp_logins()


def wrap_delete_native_bridge_dirs(
    original: Callable[..., Awaitable[None]], module: Any
) -> Callable[..., Awaitable[None]]:
    """Also remove the session's Copilot bridge dir; on Windows, retry held Codex dirs."""

    @functools.wraps(original)
    async def delete(*, server_client: Any, session_id: str) -> None:
        from omnigent.harnesses.copilot_native.bridge import bridge_dir_for_session_id

        folder = bridge_dir_for_session_id(session_id)
        folders = [folder]
        if former := former_copilot_folder(folder):
            folders.append(former)
            # Its attachments outlive it: the chat of a session that goes on names them.
            if cache_dir := _own_attachments(former):
                await asyncio.to_thread(shutil.rmtree, cache_dir, ignore_errors=True)
        left = await remove_with_retries(folders, remove=_remove_copilot_bridge_dir)
        _warn_left("Copilot", left, session_id)
        if not IS_WINDOWS:
            await original(server_client=server_client, session_id=session_id)
            return
        from omnigent.harnesses.codex_native.bridge import (
            CODEX_NATIVE_BRIDGE_ID_LABEL_KEY,
            bridge_dir_for_bridge_id,
            codex_home_for_bridge_dir,
        )
        from omnigent.inner.codex_windows import release_session_temp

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
        for target in targets:
            release_session_temp(codex_home_for_bridge_dir(target))
        await original(server_client=server_client, session_id=session_id)
        left = await remove_with_retries(
            targets, remove=functools.partial(_remove_if_still_served, session_id=session_id)
        )
        _warn_left("Codex", left, session_id)
        _prune_login_keys()

    return delete
