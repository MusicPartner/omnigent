"""Cross-process file locks for state files that upstream guards with ``fcntl`` (POSIX only)."""

from __future__ import annotations

import contextlib
import functools
import json
import os
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, TypeVar

from filelock import FileLock, Timeout

from omnigent._platform import IS_WINDOWS

# Claude Code keeps ``~/.claude.json`` open for long stretches while several sessions
# start, so back off up to about 7 s in total before giving up.
_REPLACE_ATTEMPTS = 32
_REPLACE_RETRY_SECONDS = 0.05
_REPLACE_MAX_SLEEP_SECONDS = 0.25
_TRUST_LOCK_TIMEOUT_SECONDS = 30.0
_Result = TypeVar("_Result")


def wrap_token_file_lock(module: Any, original: Callable[..., Any]) -> Callable[..., Any]:
    """Serialise token refreshes across the host and the CLI with a real lock on Windows.

    Keeps upstream's optional ``timeout`` (seconds) and its ``TimeoutError`` when it expires.
    """

    @contextlib.contextmanager
    def token_file_lock(timeout: float | None) -> Iterator[None]:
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


def _retry_permission_error(call: Callable[[], _Result]) -> _Result:
    """Run ``call``, waiting out the brief sharing violation of a file being replaced."""
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            return call()
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(min(_REPLACE_RETRY_SECONDS * 2**attempt, _REPLACE_MAX_SLEEP_SECONDS))
    raise AssertionError("unreachable")


def replace_with_retry(source: str, target: Path) -> None:
    """``os.replace`` that waits out a reader briefly holding the target open on Windows."""
    _retry_permission_error(lambda: os.replace(source, target))


def wrap_retry_on_sharing_violation(original: Callable[..., _Result]) -> Callable[..., _Result]:
    """Retry a state-file read or atomic write that collides with another process on Windows.

    A reader opening the file mid-replace, or a replace while a reader holds it, gets
    ``PermissionError`` there; POSIX allows both.
    """

    @functools.wraps(original)
    def call(*args: Any, **kwargs: Any) -> _Result:
        if not IS_WINDOWS:
            return original(*args, **kwargs)
        return _retry_permission_error(lambda: original(*args, **kwargs))

    return call


def write_json_with_retry(path: Path, payload: Any) -> None:
    """Atomically write ``payload`` as JSON, retrying a replace another process blocks."""
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = handle.name
            json.dump(payload, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        replace_with_retry(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            with contextlib.suppress(OSError):
                Path(temporary).unlink(missing_ok=True)


def wrap_atomic_write_user_json(original: Callable[..., None]) -> Callable[..., None]:
    """Survive Claude Code or another runner holding ``~/.claude.json`` open on Windows."""

    @functools.wraps(original)
    def atomic_write_user_json(path: Path, payload: Any) -> None:
        if IS_WINDOWS:
            write_json_with_retry(path, payload)
        else:
            original(path, payload)

    return atomic_write_user_json


def wrap_ensure_claude_workspace_trusted(
    module: Any, original: Callable[..., None]
) -> Callable[..., None]:
    """Serialise runners' trust writes so one cannot drop another's new ``--add-dir`` entry.

    A lost entry shows Claude Code's "Adding a new directory" question, which no one answers.
    """

    @functools.wraps(original)
    def ensure_claude_workspace_trusted(
        workspace: Path, env: Any = None, *, added_dirs: Any = ()
    ) -> None:
        if not IS_WINDOWS:
            return original(workspace, env, added_dirs=added_dirs)
        lock_path = Path(module._BRIDGE_ROOT_PARENT) / "claude-config.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with FileLock(str(lock_path), timeout=_TRUST_LOCK_TIMEOUT_SECONDS):
                return original(workspace, env, added_dirs=added_dirs)
        except Timeout:
            # A stuck holder must not block the launch; write unlocked as upstream does.
            return original(workspace, env, added_dirs=added_dirs)

    return ensure_claude_workspace_trusted


def set_disabled_on_windows(module: Any, key: Any, disabled: bool) -> None:
    """Windows ``mcp_disabled_servers.set_disabled``: a file lock instead of ``flock``."""
    module._validate(key)
    temporary: str | None = None
    try:
        path = module.global_config_path().parent / module.FILENAME
        with module._write_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with FileLock(str(path.with_suffix(".lock"))):
                entries = module._read(path, for_write=True)
                if disabled and key not in entries:
                    entries.append(key)
                elif not disabled:
                    entries = [entry for entry in entries if entry != key]
                document = {
                    "version": 1,
                    "disabled": [
                        {
                            "harness": entry.harness,
                            "server": entry.server,
                            **({"plugin": entry.plugin} if entry.plugin is not None else {}),
                        }
                        for entry in entries
                    ],
                }
                payload = (json.dumps(document, indent=2) + "\n").encode()
                if len(payload) > module._MAX_BYTES:
                    raise module.DisabledServerWriteError("io")
                with tempfile.NamedTemporaryFile(
                    dir=path.parent, prefix=f".{module.FILENAME}.", delete=False
                ) as stream:
                    temporary = stream.name
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                replace_with_retry(temporary, path)
                temporary = None
    except OSError as error:
        raise module.DisabledServerWriteError("io") from error
    finally:
        if temporary is not None:
            with contextlib.suppress(OSError):
                Path(temporary).unlink(missing_ok=True)


def wrap_set_disabled(module: Any, original: Callable[..., None]) -> Callable[..., None]:
    """Use the lock-based writer on Windows, where upstream refuses every write."""

    @functools.wraps(original)
    def set_disabled(key: Any, disabled: bool) -> None:
        if IS_WINDOWS:
            set_disabled_on_windows(module, key, disabled)
        else:
            original(key, disabled)

    return set_disabled
