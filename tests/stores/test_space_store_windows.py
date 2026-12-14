"""Windows: space files stay confined, and deleting a space waits out an open file."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

from omnigent import windows_paths
from omnigent.stores.space_store import InvalidInput, NotFound
from omnigent.stores.space_store.local import LocalSpaceStore

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path and rename rules")

ALICE = "alice@example.com"


@pytest.fixture
def store(tmp_path: Path) -> LocalSpaceStore:
    return LocalSpaceStore(str(tmp_path / "spaces"))


def test_verbatim_prefix_is_dropped_only_from_the_front() -> None:
    assert windows_paths.without_verbatim_prefix("\\\\?\\C:\\a\\b") == "C:\\a\\b"
    assert windows_paths.without_verbatim_prefix("\\\\?\\UNC\\host\\share\\x") == (
        "\\\\host\\share\\x"
    )
    assert windows_paths.without_verbatim_prefix("C:\\a\\\\?\\b") == "C:\\a\\\\?\\b"


def test_a_verbatim_resolve_inside_the_scope_is_not_an_escape(
    store: LocalSpaceStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``resolve()`` returns ``\\\\?\\C:\\...`` for a component another writer is creating.

    The root resolved plainly, so a file inside the scope was refused as an escape.
    """
    files = store.space_files(store.create(ALICE, "Board").id)
    files.mkdirs("data/cards/c1")
    plain_resolve = Path.resolve

    def resolve(path: Path, strict: bool = False) -> Path:
        resolved = plain_resolve(path, strict=strict)
        return Path("\\\\?\\" + str(resolved)) if "cards" in path.parts else resolved

    monkeypatch.setattr(Path, "resolve", resolve)

    files.create_json("data/cards/c1/00000001.json", {"n": 1})

    assert files.read_json("data/cards/c1/00000001.json") == {"n": 1}


@pytest.mark.parametrize(
    "path",
    ["../escaped.json", "data/../../escaped.json", "\\\\?\\C:\\escaped.json"],
)
def test_escaping_paths_are_still_refused(store: LocalSpaceStore, path: str) -> None:
    files = store.space_files(store.create(ALICE, "Board").id)

    with pytest.raises(InvalidInput):
        files.create_json(path, {"n": 1})


def test_a_junction_out_of_the_scope_is_still_refused(
    store: LocalSpaceStore, tmp_path: Path
) -> None:
    import _winapi

    space = store.create(ALICE, "Board")
    files = store.space_files(space.id)
    files.mkdirs("data")
    outside = tmp_path / "outside"
    outside.mkdir()
    root: Path = files._root  # type: ignore[attr-defined]
    _winapi.CreateJunction(str(outside), str(root / "data" / "link"))

    with pytest.raises(InvalidInput, match="escapes its scope"):
        files.create_json("data/link/escaped.json", {"n": 1})
    with pytest.raises(InvalidInput, match="escapes its scope"):
        files.create_json("DATA/LINK/escaped.json", {"n": 1})
    assert list(outside.iterdir()) == []


def test_delete_waits_for_a_file_held_open_in_the_space(store: LocalSpaceStore) -> None:
    """Windows refuses to rename a directory while a file under it is open."""
    space = store.create(ALICE, "Board")
    files = store.space_files(space.id)
    files.mkdirs("data")
    files.create_json("data/00000001.json", {"n": 1})
    root: Path = files._root  # type: ignore[attr-defined]
    held = (root / "data" / "00000001.json").open("rb")
    releaser = threading.Timer(0.3, held.close)
    releaser.start()
    try:
        started = time.monotonic()
        assert store.delete(space.id)
        assert time.monotonic() - started >= 0.2
    finally:
        releaser.join()
        held.close()

    assert store.get(space.id) is None
    with pytest.raises(NotFound):
        files.read_json("data/00000001.json")
