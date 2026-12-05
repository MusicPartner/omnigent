"""Cross-process bridge-state lock for native Codex on Windows, where ``fcntl`` is absent."""

from __future__ import annotations

import contextlib
import functools
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from filelock import FileLock

from omnigent import _platform

_LOCK_TIMEOUT_S = 30.0


def wrap_bridge_state_lock(
    original: Callable[..., Any], default_lock_file: str
) -> Callable[..., Any]:
    """Hold a ``FileLock`` on Windows; POSIX keeps upstream's ``flock``."""

    @contextlib.contextmanager
    @functools.wraps(original)
    def bridge_state_lock(bridge_dir: Path, lock_file: str = default_lock_file) -> Iterator[None]:
        if not _platform.IS_WINDOWS:
            with original(bridge_dir, lock_file):
                yield
            return
        bridge_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with FileLock(os.fspath(bridge_dir / lock_file), timeout=_LOCK_TIMEOUT_S):
            yield

    return bridge_state_lock
