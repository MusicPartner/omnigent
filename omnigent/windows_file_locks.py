"""Cross-process file locks for state files that upstream guards with ``fcntl`` (POSIX only)."""

from __future__ import annotations

import contextlib
import functools
import glob
import json
import os
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, TypeVar

from omnigent._platform import IS_WINDOWS

# ``filelock`` is imported where a lock is taken: omnigent's package import must work in
# processes started without site-packages (the sandbox exec launcher).

# Claude Code keeps ``~/.claude.json`` open for long stretches while several sessions
# start, so back off up to about 7 s in total before giving up.
_REPLACE_ATTEMPTS = 32
_REPLACE_RETRY_SECONDS = 0.05
_REPLACE_MAX_SLEEP_SECONDS = 0.25
_TRUST_LOCK_TIMEOUT_SECONDS = 30.0
# Longer than any writer waits for its replace.
_LEFT_BY_A_CRASH_SECONDS = 60.0
_Result = TypeVar("_Result")


def wrap_token_file_lock(module: Any, original: Callable[..., Any]) -> Callable[..., Any]:
    """Serialise token refreshes across the host and the CLI with a real lock on Windows.

    Keeps upstream's optional ``timeout`` (seconds) and its ``TimeoutError`` when it expires.
    """

    @contextlib.contextmanager
    def token_file_lock(timeout: float | None) -> Iterator[None]:
        from filelock import FileLock, Timeout

        lock_path = module._token_file_path().with_suffix(".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock = FileLock(str(lock_path), timeout=-1 if timeout is None else max(0.0, timeout))
        try:
            lock.acquire()
        except Timeout as exc:
            raise TimeoutError(f"token file lock not acquired within {timeout} s") from exc
        try:
            yield
        finally:
            lock.release()

    @functools.wraps(original)
    def select_lock(timeout: float | None = None) -> Any:
        if IS_WINDOWS:
            return token_file_lock(timeout)
        return original() if timeout is None else original(timeout=timeout)

    return select_lock


def _retry_permission_error(
    call: Callable[[], _Result], attempts: int = _REPLACE_ATTEMPTS
) -> _Result:
    """Run ``call``, waiting out the brief sharing violation of a file being replaced."""
    for attempt in range(attempts):
        try:
            return call()
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(min(_REPLACE_RETRY_SECONDS * 2**attempt, _REPLACE_MAX_SLEEP_SECONDS))
    raise AssertionError("unreachable")


def replace_with_retry(source: str, target: Path) -> None:
    """``os.replace`` that waits out a reader briefly holding the target open on Windows."""
    _retry_permission_error(lambda: os.replace(source, target))


def wrap_retry_on_sharing_violation(
    original: Callable[..., _Result], *, attempts: int = _REPLACE_ATTEMPTS
) -> Callable[..., _Result]:
    """Retry a state-file read or atomic write that collides with another process on Windows.

    A reader opening the file mid-replace, or a replace while a reader holds it, gets
    ``PermissionError`` there; POSIX allows both.
    """

    @functools.wraps(original)
    def call(*args: Any, **kwargs: Any) -> _Result:
        if not IS_WINDOWS:
            return original(*args, **kwargs)
        return _retry_permission_error(lambda: original(*args, **kwargs), attempts)

    return call


def write_json_with_retry(path: Path, payload: Any) -> None:
    """Atomically write ``payload`` as JSON, retrying a replace another process blocks."""
    write_text_atomically(path, json.dumps(payload, indent=2))


def write_text_atomically(path: Path, text: str, *, attempts: int = _REPLACE_ATTEMPTS) -> None:
    """:func:`write_bytes_atomically` for UTF-8 text with the line ends of this platform."""
    data = text.replace("\n", os.linesep).encode()
    write_bytes_atomically(path, data, attempts=attempts)


def write_bytes_atomically(path: Path, data: bytes, *, attempts: int = _REPLACE_ATTEMPTS) -> None:
    """Write *data* to a new file beside *path*, then put it in the place of *path*.

    On Windows the file has the rights of its folder; elsewhere only this user can read it.
    The temporary file is created once. ``tempfile`` tries name after name, practically
    forever, in a folder where Windows denies this user new files.

    :param attempts: How often to try the replace while another process holds *path* open.
    :raises OSError: When the folder takes no new file or *path* stays blocked.
    """
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    _remove_left_by_a_crash(path)
    binary = getattr(os, "O_BINARY", 0)
    handle = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | binary, 0o600)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        _retry_permission_error(lambda: os.replace(temporary, path), attempts)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise


def _remove_left_by_a_crash(path: Path) -> None:
    """Remove old temporary files of *path*, which can hold a sign-in; another writer's is new."""
    ours = f".{glob.escape(path.name)}.{'[0-9a-f]' * 32}.tmp"
    with contextlib.suppress(OSError):
        for left in path.parent.glob(ours):
            if time.time() - left.lstat().st_mtime > _LEFT_BY_A_CRASH_SECONDS:
                left.unlink()


def wrap_atomic_write_user_json(original: Callable[..., None]) -> Callable[..., None]:
    """Survive Claude Code or another runner holding ``~/.claude.json`` open on Windows."""

    @functools.wraps(original)
    def atomic_write_user_json(path: Path, payload: Any) -> None:
        if IS_WINDOWS:
            write_json_with_retry(path, payload)
        else:
            original(path, payload)

    return atomic_write_user_json


def wrap_ensure_claude_workspace_trusted(original: Callable[..., None]) -> Callable[..., None]:
    """Wait longer than upstream's 5 s for the trust lock on Windows.

    A holder there can spend seconds replacing ``~/.claude.json`` while Claude Code has it
    open (:func:`_retry_permission_error`), and a timeout fails the other session's launch.
    """

    @functools.wraps(original)
    def ensure_claude_workspace_trusted(*args: Any, **kwargs: Any) -> None:
        from filelock import Timeout

        deadline = time.monotonic() + _TRUST_LOCK_TIMEOUT_SECONDS
        while True:
            try:
                return original(*args, **kwargs)
            except Timeout:
                if not IS_WINDOWS or time.monotonic() >= deadline:
                    raise

    return ensure_claude_workspace_trusted
