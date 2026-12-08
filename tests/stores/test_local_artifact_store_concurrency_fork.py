"""Concurrent ``LocalArtifactStore.put`` calls for one key must not fail on Windows."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from omnigent.stores.artifact_store.local import LocalArtifactStore

_KEY = "agents/agent_shared/bundle.tar.gz"


def test_threads_writing_one_key_do_not_fail(tmp_path: Path) -> None:
    store = LocalArtifactStore(str(tmp_path))
    payloads = [bytes([writer]) * 2048 for writer in range(6)]

    def write_repeatedly(payload: bytes) -> None:
        for _ in range(40):
            store.put(_KEY, payload)
            assert store.get(_KEY) in payloads

    with ThreadPoolExecutor(max_workers=len(payloads)) as pool:
        for future in [pool.submit(write_repeatedly, payload) for payload in payloads]:
            future.result()

    assert store.get(_KEY) in payloads
    assert [path.name for path in (tmp_path / "agents" / "agent_shared").iterdir()] == [
        "bundle.tar.gz"
    ]


@pytest.mark.parametrize(
    "key", ["../outside", "a/../../outside", "/abs/path", "C:/abs", "a\\b", ""]
)
def test_unsafe_keys_are_rejected(tmp_path: Path, key: str) -> None:
    store = LocalArtifactStore(str(tmp_path))

    with pytest.raises(ValueError):
        store.put(key, b"x")


def test_nested_key_stays_under_root(tmp_path: Path) -> None:
    store = LocalArtifactStore(str(tmp_path / "root"))

    store.put("a/./b//c.bin", b"data")

    assert (tmp_path / "root" / "a" / "b" / "c.bin").read_bytes() == b"data"
