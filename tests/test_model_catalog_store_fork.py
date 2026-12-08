"""Fork-owned model-catalog store tests, kept out of the upstream test module."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from omnigent.models import model_catalog_store as store
from tests.test_model_catalog_store import _ROWS


@pytest.fixture(autouse=True)
def _isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path))


def test_write_catalog_fails_fast_when_temp_file_is_not_writable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Windows must not retry an access-denied temporary file indefinitely."""
    attempts = 0

    def _deny_open(*args: object, **kwargs: object) -> int:
        nonlocal attempts
        attempts += 1
        raise PermissionError("catalog directory is not writable")

    monkeypatch.setattr(store.os, "open", _deny_open)

    store.write_catalog("claude-native", "abc123", _ROWS)

    assert attempts == 1


async def test_ensure_catalog_persists_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A slow filesystem must not block host tunnel requests or heartbeats."""
    event_loop_thread = threading.get_ident()
    write_threads: list[int] = []

    def _write_catalog(harness: str, fingerprint: str, rows: list[dict[str, object]]) -> None:
        write_threads.append(threading.get_ident())

    async def _probe() -> list[dict[str, object]]:
        return _ROWS

    monkeypatch.setattr(store, "write_catalog", _write_catalog)

    assert await store.ensure_catalog("claude-native", "abc123", _probe) == _ROWS
    assert len(write_threads) == 1
    assert write_threads[0] != event_loop_thread
