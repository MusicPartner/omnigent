"""The fork's token-file lock keeps upstream's optional ``timeout`` on every platform."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from filelock import FileLock

from omnigent import windows_file_locks


def _module(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(_token_file_path=lambda: tmp_path / "auth_tokens.json")


def test_posix_passes_the_timeout_to_upstream(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[dict[str, object]] = []

    @contextlib.contextmanager
    def original(**kwargs: object) -> Iterator[None]:
        calls.append(kwargs)
        yield

    monkeypatch.setattr(windows_file_locks, "IS_WINDOWS", False)
    lock = windows_file_locks.wrap_token_file_lock(_module(tmp_path), original)
    with lock():
        pass
    with lock(timeout=2.5):
        pass
    assert calls == [{}, {"timeout": 2.5}]


def test_windows_lock_times_out_with_upstreams_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(windows_file_locks, "IS_WINDOWS", True)
    lock = windows_file_locks.wrap_token_file_lock(_module(tmp_path), lambda **_: None)
    holder = FileLock(str(tmp_path / "auth_tokens.lock"))
    with holder:
        with pytest.raises(TimeoutError):
            with lock(timeout=0.1):
                pass
    # Released by the holder: the same lock is now acquired, with and without a timeout.
    with lock(timeout=0.5):
        pass
    with lock():
        pass
