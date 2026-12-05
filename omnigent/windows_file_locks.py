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
from typing import Any

from filelock import FileLock

from omnigent._platform import IS_WINDOWS

_REPLACE_ATTEMPTS = 20
_REPLACE_RETRY_SECONDS = 0.05


def wrap_token_file_lock(module: Any, original: Callable[[], Any]) -> Callable[[], Any]:
    """Serialise token refreshes across the host and the CLI with a real lock on Windows."""

    @contextlib.contextmanager
    def token_file_lock() -> Iterator[None]:
        lock_path = module._token_file_path().with_suffix(".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(str(lock_path)):
            yield

    @functools.wraps(original)
    def select_lock() -> Any:
        return token_file_lock() if IS_WINDOWS else original()

    return select_lock


def replace_with_retry(source: str, target: Path) -> None:
    """``os.replace`` that waits out a reader briefly holding the target open on Windows."""
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(_REPLACE_RETRY_SECONDS)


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
