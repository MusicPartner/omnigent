"""Windows: space files stay confined, and deleting a space waits out an open file."""

from __future__ import annotations

import ntpath
import os
import sys
import threading
import time
from pathlib import Path

import pytest

from omnigent import windows_paths
from omnigent.spaces.documents import ImmutableDocumentStore
from omnigent.stores.space_store import CorruptData, InvalidInput, NotFound
from omnigent.stores.space_store.local import LocalSpaceStore

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path and rename rules")

ALICE = "alice@example.com"


def _is_file_name_here(name: str) -> bool:
    """Whether this Windows reads *name* in a folder as a file name; older versions differ."""
    return ntpath.abspath(f"C:\\folder\\{name}") == f"C:\\folder\\{name}"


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


def test_reading_a_directory_as_a_file_is_corrupt_data(store: LocalSpaceStore) -> None:
    files = store.space_files(store.create(ALICE, "Board").id)
    files.mkdirs("data/cards")

    with pytest.raises(CorruptData, match="found a directory"):
        files.read_json("data/cards")


@pytest.mark.parametrize(
    "name",
    [
        *("NUL", "NUL ", "NUL.", "NUL:", "C:", "C:name", "name:stream", "name.", "name "),
        # These name the folder they are in, so deleting them would delete that.
        *("...", ".. ", ". ."),
        # Windows makes this folder and can then neither open nor delete it.
        "name.::$INDEX_ALLOCATION",
    ],
)
@pytest.mark.parametrize("folder", ["", "data/"])
def test_a_name_windows_gives_another_meaning_is_no_space_path(
    store: LocalSpaceStore, folder: str, name: str
) -> None:
    files = store.space_files(store.create(ALICE, "Board").id)
    files.mkdirs("data")
    files.create_json("data/kept.json", {"n": 1})
    path = folder + name

    for refused in (path, f"{path}/below.json"):
        for call in (
            files.read_json,
            files.list_paths,
            files.mkdirs,
            files.delete_tree,
            lambda path: files.create_json(path, {"n": 1}),
            lambda path: files.list_page(path, after=None, limit=1),
        ):
            with pytest.raises(InvalidInput, match="Invalid space file path"):
                call(refused)
    assert os.listdir(files._root) == ["data"]  # type: ignore[attr-defined]
    assert files.list_paths("data") == ["kept.json"]


@pytest.mark.parametrize("name", ["con", "COM1", "nul.json", "aux .json"])
def test_an_old_device_name_is_served_where_windows_reads_it_as_a_file_name(
    store: LocalSpaceStore, name: str
) -> None:
    files = store.space_files(store.create(ALICE, "Board").id)

    if _is_file_name_here(name):
        files.create_json(name, {"n": 1})
        assert files.read_json(name) == {"n": 1}
    else:
        with pytest.raises(InvalidInput, match="Invalid space file path"):
            files.create_json(name, {"n": 1})


def test_records_with_the_id_of_an_old_device_are_kept_and_listed(store: LocalSpaceStore) -> None:
    files = store.space_files(store.create(ALICE, "Board").id)
    records = ImmutableDocumentStore(files, "data")
    ids = ["ok1", *filter(_is_file_name_here, ("con", "aux", "com1", "lpt1"))]

    made = {id: records.create("cards", id, {"id": id}, f"create:{id}", ALICE) for id in ids}

    assert [item.id for item in records.list("cards").items] == ids
    for id in ids:
        assert records.get("cards", id) == made[id]
        records.delete("cards", id, made[id].version, f"delete:{id}", ALICE)
    assert not records.list("cards").items


@pytest.mark.parametrize("name", ["console.json", "com10", "nullable", "c"])
def test_a_name_that_only_resembles_a_device_is_served(store: LocalSpaceStore, name: str) -> None:
    files = store.space_files(store.create(ALICE, "Board").id)

    files.create_json(name, {"n": 1})

    assert files.read_json(name) == {"n": 1}


@pytest.mark.parametrize("whole_space", [True, False])
def test_deleting_a_folder_removes_a_junction_in_it_and_keeps_its_target(
    store: LocalSpaceStore, tmp_path: Path, whole_space: bool
) -> None:
    import _winapi

    space = store.create(ALICE, "Board")
    files = store.space_files(space.id)
    files.mkdirs("data")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "kept.txt").write_text("kept")
    root: Path = files._root  # type: ignore[attr-defined]
    _winapi.CreateJunction(str(outside), str(root / "data" / "link"))

    if whole_space:
        store.delete(space.id)
    else:
        files.delete_tree("data")

    assert [entry.name for entry in outside.iterdir()] == ["kept.txt"]
    assert list((tmp_path / "spaces" / ".trash").iterdir()) == []


def test_a_trash_folder_that_is_a_junction_is_not_emptied(
    store: LocalSpaceStore, tmp_path: Path
) -> None:
    import _winapi

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "kept.txt").write_text("kept")
    _winapi.CreateJunction(str(outside), str(tmp_path / "spaces" / ".trash"))

    reopened = LocalSpaceStore(str(tmp_path / "spaces"))
    assert reopened.delete(reopened.create(ALICE, "Board").id)

    assert (outside / "kept.txt").read_text() == "kept"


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


@pytest.mark.parametrize("released", [True, False])
@pytest.mark.parametrize("operation", ["rename", "owner head", "delete tree", "delete user"])
def test_a_rename_waits_shortly_for_a_scanner(
    store: LocalSpaceStore, monkeypatch: pytest.MonkeyPatch, operation: str, released: bool
) -> None:
    """A virus scanner opens a file just written; Windows then refuses to rename it."""
    space = store.create(ALICE, "Board")
    files = store.user_files(ALICE)
    files.mkdirs("data")
    files.create_json("data/00000001.json", {"n": 1})
    root = store._root
    owner_dir = store._owner_dir(ALICE)
    scanned, call = {
        "rename": (
            root / "spaces" / space.id / "space.json",
            lambda: store.rename(space.id, "Renamed"),
        ),
        "owner head": (owner_dir / "head.json", lambda: store._write_head(owner_dir, 0, 1)),
        "delete tree": (
            files._root / "data" / "00000001.json",  # type: ignore[attr-defined]
            lambda: files.delete_tree("data"),
        ),
        "delete user": (
            files._root / "data" / "00000001.json",  # type: ignore[attr-defined]
            lambda: store.delete_user_files(ALICE),
        ),
    }[operation]
    if not released:
        monkeypatch.setattr(time, "sleep", lambda _seconds: None)

    with scanned.open("rb") as held:
        if released:
            releaser = threading.Timer(0.3, held.close)
            releaser.start()
            call()
            releaser.join()
        else:
            with pytest.raises(PermissionError):
                call()

    if released and operation == "rename":
        assert store.get(space.id).name == "Renamed"  # type: ignore[union-attr]
    elif released and operation == "owner head":
        assert store._read_head(owner_dir) == (0, 1)
    elif released:
        with pytest.raises(NotFound):
            files.read_json("data/00000001.json")
    else:
        assert scanned.exists()
    assert list((root / ".tmp").iterdir()) == []


@pytest.mark.parametrize(
    ("name", "valid"),
    [
        ("n" * 255, True),
        ("n" * 256, False),
        ("å" * 255, True),
        # Windows counts UTF-16 units, two for each of these.
        ("\U0001f600" * 127, True),
        ("\U0001f600" * 128, False),
    ],
)
def test_a_name_longer_than_windows_stores_is_no_space_path(
    store: LocalSpaceStore, name: str, valid: bool
) -> None:
    files = store.user_files(ALICE)
    files.mkdirs("data")

    if valid:
        files.create_json(f"data/{name}", {"n": 1})
        assert files.read_json(f"data/{name}") == {"n": 1}
        return
    for call in (
        files.read_json,
        files.list_paths,
        files.mkdirs,
        files.delete_tree,
        lambda path: files.create_json(path, {"n": 1}),
        lambda path: files.list_page(path, after=None, limit=1),
    ):
        with pytest.raises(InvalidInput, match="Invalid space file path"):
            call(f"data/{name}")
