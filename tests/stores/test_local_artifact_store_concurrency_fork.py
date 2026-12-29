"""Concurrent ``LocalArtifactStore.put`` calls for one key must not fail on Windows."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.windows_resolve import wrap_artifact_key_path
from tests._helpers.windows_reparse_points import link_directory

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


_UNSAFE_KEYS = ["../outside", "a/../../outside", "a/../b", "/abs/path", "C:/abs", "a\\b", "", "."]


@pytest.mark.parametrize("key", _UNSAFE_KEYS)
def test_unsafe_keys_are_rejected(tmp_path: Path, key: str) -> None:
    store = LocalArtifactStore(str(tmp_path))

    with pytest.raises(ValueError):
        store.put(key, b"x")


def test_nested_key_stays_under_root(tmp_path: Path) -> None:
    store = LocalArtifactStore(str(tmp_path / "root"))

    store.put("a/./b//c.bin", b"data")

    assert (tmp_path / "root" / "a" / "b" / "c.bin").read_bytes() == b"data"


def _resolve_during_a_replace(root: Path, key: str) -> Path:
    """Resolve *key* as when a concurrent replace made upstream's check refuse it."""

    def refuse(_store: object, _key: str) -> Path:
        raise ValueError("artifact key escapes root directory")

    return wrap_artifact_key_path(refuse)(SimpleNamespace(_root=root), key)


@pytest.mark.windows_only
def test_a_replace_during_the_check_does_not_refuse_the_file(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    (root / "agents").mkdir()

    assert _resolve_during_a_replace(root, _KEY) == root.joinpath(*_KEY.split("/"))


@pytest.mark.windows_only
@pytest.mark.parametrize("key", [*_UNSAFE_KEYS, "a./b", "NUL", "link/secret"])
def test_an_unsafe_key_stays_refused_after_the_second_check(tmp_path: Path, key: str) -> None:
    root = (tmp_path / "root").resolve()
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "secret").write_bytes(b"secret")
    link_directory(root / "link", outside)

    with pytest.raises(ValueError, match="escapes root"):
        _resolve_during_a_replace(root, key)


@pytest.mark.windows_only
def test_a_junction_out_of_the_store_is_refused(tmp_path: Path) -> None:
    store = LocalArtifactStore(str(tmp_path / "root"))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_bytes(b"secret")
    link_directory(tmp_path / "root" / "link", outside)

    with pytest.raises(ValueError, match="escapes root"):
        store.get("link/secret")
