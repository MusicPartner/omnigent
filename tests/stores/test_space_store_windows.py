"""Windows: space files stay confined, and deleting a space waits out an open file."""

from __future__ import annotations

import contextlib
import ntpath
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import pytest

from omnigent import windows_paths, windows_reparse
from omnigent._fork import confined_fs
from omnigent.spaces.documents import ImmutableDocumentStore
from omnigent.stores.space_store import CorruptData, InvalidInput, NotFound, SpaceFiles
from omnigent.stores.space_store.local import LocalSpaceFiles, LocalSpaceStore
from tests._helpers.windows_reparse_points import convert_to_junction, held_oplock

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


_CALLS: dict[str, Callable[[SpaceFiles], object]] = {
    "read": lambda files: files.read_json("data/kept.json"),
    "list": lambda files: files.list_paths("data"),
    "page": lambda files: files.list_page("data", after=None, limit=9),
    "create": lambda files: files.create_json("data/new.json", {"n": 1}),
    "mkdirs": lambda files: files.mkdirs("data/new"),
    "delete": lambda files: files.delete_tree("data/kept.json"),
}


@pytest.fixture
def outside(tmp_path: Path) -> Iterator[Path]:
    """A folder beside the store, which no call may read or change."""
    folder = tmp_path / "outside"
    folder.mkdir()
    (folder / "kept.json").write_text('{"secret": 1}')
    yield folder
    assert [entry.name for entry in folder.iterdir()] == ["kept.json"]
    assert (folder / "kept.json").read_text() == '{"secret": 1}'


def _answer(call: Callable[[], object]) -> str:
    """``served`` or the refusal; whatever is served never comes from outside."""
    try:
        result = call()
    except (InvalidInput, NotFound) as exc:
        return type(exc).__name__
    assert "secret" not in repr(result) and "kept" not in repr(result)
    return "served"


def _replace_by_junction(folder: Path, target: Path) -> None:
    import _winapi

    folder.rename(folder.with_name("moved away"))
    _winapi.CreateJunction(str(target), str(folder))


@pytest.mark.parametrize("swap", [convert_to_junction, _replace_by_junction])
@pytest.mark.parametrize("call", _CALLS)
def test_a_folder_swapped_after_the_check_never_leads_out_of_the_store(
    store: LocalSpaceStore,
    outside: Path,
    monkeypatch: pytest.MonkeyPatch,
    call: str,
    swap: Callable[[Path, Path], None],
) -> None:
    files = store.space_files(store.create(ALICE, "Board").id)
    files.mkdirs("data")
    folder: Path = files._root / "data"  # type: ignore[attr-defined]
    checked = LocalSpaceFiles._resolve

    def resolve(self: LocalSpaceFiles, path: str) -> Path:
        target = checked(self, path)
        if not folder.is_junction():
            swap(folder, outside)
        return target

    monkeypatch.setattr(LocalSpaceFiles, "_resolve", resolve)

    # Deleting what is no longer there succeeds, as it does for a missing file.
    assert _answer(lambda: _CALLS[call](files)) == ("served" if call == "delete" else "NotFound")
    assert folder.is_junction()


@pytest.mark.parametrize("call", _CALLS)
def test_a_folder_converted_while_the_call_holds_it_never_leads_out(
    store: LocalSpaceStore, outside: Path, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    """Windows lets a held folder be turned into a junction in place as long as it is empty."""
    files = store.space_files(store.create(ALICE, "Board").id)
    files.mkdirs("data")
    folder: Path = files._root / "data"  # type: ignore[attr-defined]
    held = windows_reparse.hold_beneath

    @contextlib.contextmanager
    def hold(base: Path, parts: Sequence[str]) -> Iterator[int]:
        with held(base, parts) as fd:
            if parts[-1:] == ("data",):
                convert_to_junction(folder, outside)
            yield fd

    monkeypatch.setattr(windows_reparse, "hold_beneath", hold)

    _answer(lambda: _CALLS[call](files))

    assert folder.is_junction()


@pytest.mark.parametrize("call", _CALLS)
def test_a_space_whose_files_folder_is_a_junction_serves_nothing(
    store: LocalSpaceStore, outside: Path, call: str
) -> None:
    files = store.space_files(store.create(ALICE, "Board").id)
    (outside.parent / "elsewhere" / "data").mkdir(parents=True)
    (outside.parent / "elsewhere" / "data" / "kept.json").write_text('{"secret": 1}')
    _replace_by_junction(files._root, outside.parent / "elsewhere")  # type: ignore[attr-defined]

    assert _answer(lambda: _CALLS[call](files)) == "InvalidInput"
    assert os.listdir(outside.parent / "elsewhere" / "data") == ["kept.json"]


def test_renaming_a_space_whose_folder_was_swapped_writes_nothing_outside(
    store: LocalSpaceStore, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    space = store.create(ALICE, "Board")
    read = store._read_record

    def read_then_swap(space_id: str) -> object:
        found = read(space_id)
        _replace_by_junction(store._space_dir(space_id), outside)
        return found

    monkeypatch.setattr(store, "_read_record", read_then_swap)

    assert store.rename(space.id, "Renamed") is None


def test_making_folders_reports_one_deleted_meanwhile_as_not_found(
    store: LocalSpaceStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = store.space_files(store.create(ALICE, "Board").id)
    make = confined_fs.mkdir

    def make_then_delete(path: Path, root: Path) -> None:
        make(path, root)
        if path.name == "data":
            path.rename(path.with_name("deleted"))

    monkeypatch.setattr(confined_fs, "mkdir", make_then_delete)

    with pytest.raises(NotFound):
        files.mkdirs("data/sub")
    assert os.listdir(files._root / "deleted") == []  # type: ignore[attr-defined]


def test_a_file_in_the_way_of_a_folder_is_reported(store: LocalSpaceStore) -> None:
    files = store.space_files(store.create(ALICE, "Board").id)
    files.create_json("data", {"n": 1})

    for path in ("data", "data/sub"):
        with pytest.raises(InvalidInput, match="in the way"):
            files.mkdirs(path)
    with pytest.raises(NotFound):
        files.list_paths("data")
    with pytest.raises(NotFound):
        files.create_json("data/new.json", {"n": 1})


def test_a_store_reached_through_a_junction_is_served(tmp_path: Path) -> None:
    """The store's own folder may be a link: only what is beneath it is held to be none."""
    import _winapi

    (tmp_path / "real").mkdir()
    _winapi.CreateJunction(str(tmp_path / "real"), str(tmp_path / "linked"))
    store = LocalSpaceStore(str(tmp_path / "linked"))
    space = store.create(ALICE, "Board")
    files = store.space_files(space.id)

    files.mkdirs("data/cards")
    files.create_json("data/cards/1.json", {"n": 1})

    assert files.read_json("data/cards/1.json") == {"n": 1}
    assert files.list_paths("data/cards") == ["1.json"]
    files.delete_tree("data/cards")
    assert files.list_paths("data") == []
    assert store.rename(space.id, "Renamed").name == "Renamed"  # type: ignore[union-attr]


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


@pytest.mark.parametrize("swap", [convert_to_junction, _replace_by_junction])
@pytest.mark.parametrize("opened", [False, True])
@pytest.mark.parametrize("operation", ["delete", "delete_tree", "delete_user_files"])
def test_a_trash_folder_swapped_during_the_walk_never_leads_out(
    store: LocalSpaceStore,
    outside: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    opened: bool,
    swap: Callable[[Path, Path], None],
) -> None:
    """Someone who held the deleted folder open learns where in the trash it went."""
    space = store.create(ALICE, "Board")
    of_space = operation == "delete"
    files = store.space_files(space.id) if of_space else store.user_files(ALICE)
    files.mkdirs("data/sub")
    call, below = {
        "delete": (lambda: store.delete(space.id), "files/data/sub"),
        "delete_tree": (lambda: files.delete_tree("data"), "sub"),
        "delete_user_files": (lambda: store.delete_user_files(ALICE), "data/sub"),
    }[operation]
    trash = store._root / ".trash"
    swapped: list[Path] = []

    def swap_once() -> None:
        if not swapped:
            swapped.append(trash / os.listdir(trash)[0] / below)
            # Windows refuses to rename a folder the walk holds.
            with contextlib.suppress(PermissionError):
                swap(swapped[0], outside)

    # A walk by path lists the folder; a walk by handle opens it in its parent.
    scandir, open_beneath = os.scandir, windows_reparse.open_beneath

    def listed(path: str) -> object:
        if os.path.basename(path) == "sub":
            swap_once()
        return scandir(path)

    def opened_beneath(directory: int, name: str, *args: object, **kwargs: object) -> int:
        if name == "sub" and not opened:
            swap_once()
        fd = open_beneath(directory, name, *args, **kwargs)  # type: ignore[arg-type]
        if name == "sub" and opened:
            swap_once()
        return fd

    # Never a real delete by path: it could go through the junction.
    by_path: list[str] = []

    def record(path: str | Path, **_kwargs: object) -> None:
        if trash in Path(path).parents:
            by_path.append(os.path.join(os.path.realpath(os.path.dirname(path)), "entry"))
        else:
            unlink(path)

    unlink = os.unlink
    monkeypatch.setattr(os, "scandir", listed)
    monkeypatch.setattr(windows_reparse, "open_beneath", opened_beneath)
    monkeypatch.setattr(os, "unlink", record)
    monkeypatch.setattr(os, "rmdir", record)

    call()

    assert swapped
    assert not [path for path in by_path if outside in Path(path).parents]
    assert not by_path
    monkeypatch.undo()
    store._empty_trash()  # What the swap added after the folder was listed goes next time.
    assert list(trash.iterdir()) == []


def test_emptying_the_trash_stops_at_its_budget_and_carries_on(store: LocalSpaceStore) -> None:
    from omnigent.stores.space_store import local

    trash = store._root / ".trash"
    for folder in ("a", "a/b", "c"):
        (trash / folder).mkdir(parents=True)
        for number in range(3):
            (trash / folder / f"{number}.json").write_text("{}")

    # Three folders with three files each.
    assert local._drain_trash(trash, 5) <= 5
    assert list(trash.iterdir())
    for _ in range(4):
        local._drain_trash(trash, 5)
    assert list(trash.iterdir()) == []
    assert local._drain_trash(trash.with_name("missing")) == 0


def test_emptying_the_trash_passes_over_a_file_in_use(store: LocalSpaceStore) -> None:
    from omnigent.stores.space_store import local

    trash = store._root / ".trash"
    (trash / "a").mkdir(parents=True)
    for name in ("1.json", "2.json", "3.json"):
        (trash / "a" / name).write_text("{}")

    with (trash / "a" / "2.json").open("rb"):
        local._drain_trash(trash)
        assert [entry.name for entry in (trash / "a").iterdir()] == ["2.json"]
    local._drain_trash(trash)
    assert list(trash.iterdir()) == []


@pytest.mark.parametrize("operation", ["empty", "open the store", "delete another space"])
def test_a_removal_whose_holder_does_not_let_go_ends_with_the_walk(
    store: LocalSpaceStore, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    """A reader may keep a file from being removed for as long as it likes."""
    from omnigent import windows_resolve

    monkeypatch.setattr(windows_resolve, "_TRASH_SECONDS", 0.5, raising=False)
    space = store.create(ALICE, "Board")
    trash = store._root / ".trash"
    trash.mkdir(exist_ok=True)
    for number in range(3):
        (trash / f"{number}.json").write_text("{}")
    call = {
        "empty": store._empty_trash,
        "open the store": lambda: LocalSpaceStore(str(store._root)),
        "delete another space": lambda: store.delete(space.id),
    }[operation]
    failed: list[OSError] = []

    def run() -> None:
        try:
            call()
        except OSError as exc:
            failed.append(exc)

    with contextlib.ExitStack() as holders:
        for number in range(1, 3):
            holders.enter_context(held_oplock(trash / f"{number}.json", read_handle=True))
        caller = threading.Thread(target=run, daemon=True)
        caller.start()
        caller.join(5)
        waiting = caller.is_alive()
        left = {entry.name for entry in trash.glob("*.json")}
    caller.join(10)

    assert not waiting
    assert not failed
    # One deadline for all: the second file is not tried any more, and both go next time.
    assert left == {"1.json", "2.json"}
    store._empty_trash()
    assert list(trash.iterdir()) == []


@pytest.mark.parametrize("released", [True, False])
@pytest.mark.parametrize("operation", ["read", "rename", "delete tree", "delete space", "empty"])
def test_a_file_whose_holder_does_not_let_go_ends_the_wait(
    store: LocalSpaceStore, monkeypatch: pytest.MonkeyPatch, operation: str, released: bool
) -> None:
    """A network client or an indexer holds a batch oplock: Windows makes others wait for it."""
    space = store.create(ALICE, "Board")
    files = store.space_files(space.id)
    files.mkdirs("data")
    files.create_json("data/1.json", {"n": 1})
    root: Path = files._root  # type: ignore[attr-defined]
    held, call = {
        "read": (root / "data" / "1.json", lambda: files.read_json("data/1.json")),
        # Replaces a file that is held, reading it first.
        "rename": (
            root.parent / "space.json",
            lambda: store._write_head(root.parent, 0, 1),
        ),
        # Move a folder with a held file in it.
        "delete tree": (root / "data" / "1.json", lambda: files.delete_tree("data")),
        "delete space": (root / "data" / "1.json", lambda: store.delete(space.id)),
        "empty": (store._root / ".trash" / "1.json", store._empty_trash),
    }[operation]
    if operation == "rename":
        held = root.parent / "head.json"
        held.write_text("{}")
    if operation == "empty":
        held.parent.mkdir(exist_ok=True)
        held.write_text("{}")
    failed: list[OSError] = []

    def run() -> None:
        try:
            call()
        except OSError as exc:
            failed.append(exc)

    with held_oplock(held) as release:
        caller = threading.Thread(target=run, daemon=True)
        caller.start()
        if released:
            caller.join(0.3)
            release()
        caller.join(6)
        waiting = caller.is_alive()
    caller.join(10)

    assert not waiting
    # The trash is emptied later: a file in use there is no failure.
    assert bool(failed) is (not released and operation != "empty")


@pytest.mark.parametrize("path", ["link", "data/link"])
def test_deleting_a_junction_that_stays_in_the_scope_keeps_its_target(
    store: LocalSpaceStore, outside: Path, path: str
) -> None:
    import _winapi

    files = store.space_files(store.create(ALICE, "Board").id)
    files.mkdirs("data")
    files.mkdirs("kept")
    files.create_json("kept/1.json", {"n": 1})
    root: Path = files._root  # type: ignore[attr-defined]
    _winapi.CreateJunction(str(root / "kept"), str(root / path))
    assert files.read_json(f"{path}/1.json") == {"n": 1}

    files.delete_tree(path)
    # One that leads out is removed in the same way: only the junction itself.
    _winapi.CreateJunction(str(outside), str(root / "out"))
    files.delete_tree("out")

    assert not os.path.lexists(root / path)
    assert not os.path.lexists(root / "out")
    assert files.read_json("kept/1.json") == {"n": 1}
    assert list((store._root / ".trash").iterdir()) == []


def test_a_space_replaced_by_a_junction_is_left_out_of_its_owners_page(
    store: LocalSpaceStore, outside: Path
) -> None:
    kept, replaced, last = (store.create(ALICE, name) for name in ("Kept", "Replaced", "Last"))
    _replace_by_junction(store._space_dir(replaced.id), outside)

    found: list[str] = []
    cursor = None
    while True:
        page, cursor = store.list_owned_page(ALICE, limit=1, after=cursor)
        found += [space.id for space in page]
        if cursor is None:
            break

    assert sorted(found) == sorted([kept.id, last.id])
    # Its index entry stays: put back, the space is listed again.
    store._space_dir(replaced.id).rmdir()
    store._space_dir(replaced.id).with_name("moved away").rename(store._space_dir(replaced.id))
    assert len(store.list_owned_page(ALICE, limit=9)[0]) == 3
