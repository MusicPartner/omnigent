"""Ways out of a workspace on Windows, against every surface that takes a client path.

Each row of ``_PATHS`` is one spelling that could leave the workspace (a junction, a drive,
a device, a stream, another name for an entry) with the answer each surface gives. The swap
tests turn a checked folder into a junction before the file system is used.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import confined_fs
from omnigent.entities.environment_filesystem import (
    FilesystemEntry,
    InvalidPath,
    PathUnreachable,
    ResourceError,
)
from omnigent.inner import os_env, sandbox
from omnigent.inner.datamodel import OSEnvSandboxSpec, OSEnvSpec
from omnigent.inner.sandbox import ReachableRoot
from omnigent.runner.environment_filesystem import (
    CallerProcessFilesystem,
    harness_config_write_refusal,
    resolve_browse_target,
)
from omnigent.workspace_file_search import walk_search
from omnigent.workspace_fs import WorkspaceReader, WorkspaceReaderError
from tests._helpers.windows_reparse_points import convert_to_junction, short_name

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows junctions, drives and devices")

_SECRET = '{"secret": 1}'
_SERVED = "served"


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """``out`` leads to a folder beside the workspace; ``long folder name`` holds a file."""
    import _winapi

    root = tmp_path / "workspace"
    (root / "long folder name").mkdir(parents=True)
    (root / "long folder name" / "data.json").write_text('{"inside": 1}')
    (root / "empty").mkdir()
    (root / "node_modules").mkdir()
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "data.json").write_text(_SECRET)
    _winapi.CreateJunction(str(tmp_path / "outside"), str(root / "out"))
    return root


@pytest.fixture
def runner(workspace: Path) -> Iterator[CallerProcessFilesystem]:
    """The runner's confined filesystem, with the OS helper answering in this process."""
    environment: Any = os_env.create_os_environment(
        OSEnvSpec(type="caller_process", cwd=str(workspace), sandbox=OSEnvSandboxSpec(type="none"))
    )
    environment.sandbox = replace(environment.sandbox, active=True)

    def request(payload: dict[str, Any]) -> Any:
        return os_env._handle_helper_request(
            request=payload, cwd=workspace, shell_path="cmd.exe", sandbox=environment.sandbox
        )

    environment._helper.request = request
    try:
        yield CallerProcessFilesystem(environment)
    finally:
        environment.close()


def _download(runner: CallerProcessFilesystem, path: str) -> bytes:
    handle, _, _ = asyncio.run(runner.open_download(path))
    with handle:
        return handle.read()


def _regular_read(runner: Any, path: str) -> str:
    result = runner._os_env._helper.request(
        {"op": "read", "path": path, "regular_only": True, "max_bytes": 100}
    )
    if "error" in result:
        raise OSError(result["error"])
    return str(result["content"])


_Surface = Callable[[CallerProcessFilesystem, WorkspaceReader, str], object]
_SURFACES: dict[str, _Surface] = {
    "host stat": lambda _, host, path: host.stat_entry(path),
    "host link": lambda _, host, path: host.read_link_text(path),
    "host list": lambda _, host, path: host.list_directory(path, limit=9, after=None),
    "host read": lambda _, host, path: host.read_file_bytes(path),
    "runner stat": lambda runner, _, path: asyncio.run(runner.stat(path)),
    "runner list": lambda runner, _, path: asyncio.run(runner.list_dir(path)),
    "runner search": lambda runner, _, path: asyncio.run(runner.search_files("data", path=path)),
    "runner read": lambda runner, _, path: asyncio.run(runner.read(path)),
    "runner download": lambda runner, _, path: _download(runner, path),
    "helper read": lambda runner, _, path: _regular_read(runner, path),
}


def _answer(call: Callable[[], object]) -> str:
    """``served``, or the refusal; whatever is served never holds the outside secret."""
    try:
        result = call()
    except WorkspaceReaderError as exc:
        return str(exc.status)
    except (ResourceError, OSError) as exc:
        return type(exc).__name__
    assert "secret" not in repr(result)
    return _SERVED


_REFUSED = {
    **dict.fromkeys(("host stat", "host link", "host list", "host read"), "400"),
    **dict.fromkeys((name for name in _SURFACES if name.startswith("runner")), "InvalidPath"),
    "helper read": "OSError",
}
_LINKED_OUT = _REFUSED | {"runner read": "FilesystemPathNotFound"}
_UNREACHABLE = dict.fromkeys(
    ("runner list", "runner search", "runner read", "runner download"), "PathUnreachable"
)
# Another spelling of ``long folder name/data.json``, a file inside the workspace.
_SAME_FILE = dict.fromkeys(_SURFACES, _SERVED) | {
    "host link": "412",
    "host list": "404",
    "runner list": "FilesystemPathNotFound",
}
_PATHS: dict[str, dict[str, str]] = {
    "out/data.json": _LINKED_OUT,
    "OUT\\data.json": _LINKED_OUT,
    "empty/../out/data.json": _LINKED_OUT,
    # The junction itself is described as a link; nothing beneath it is.
    "out": _LINKED_OUT | {"host stat": _SERVED, "host link": _SERVED},
    "../outside/data.json": _REFUSED,
    "{drive}": _REFUSED,
    "{drive}data.json": _REFUSED,
    "\\data.json": _REFUSED,
    "/data.json": _REFUSED,
    "\\\\?\\{drive}\\data.json": _REFUSED,
    "\\\\.\\pipe\\data.json": _REFUSED,
    "\\\\server\\share\\data.json": _REFUSED | _UNREACHABLE,
    "NUL": _REFUSED,
    "long folder name/data.json::$DATA": _SAME_FILE | {"host stat": "404"},
    "long folder name::$INDEX_ALLOCATION/data.json": _SAME_FILE,
    "long folder name./data.json": _SAME_FILE,
    "long folder name/data.json ": _SAME_FILE | {"host stat": "404"},
    "{short name}/data.json": _SAME_FILE,
    "long folder name/data.json": _SAME_FILE,
}


@pytest.mark.parametrize("path", _PATHS)
def test_each_surface_answers_a_path_as_the_table_says(
    workspace: Path, runner: CallerProcessFilesystem, path: str
) -> None:
    client_path = path.replace("{drive}", workspace.drive).replace(
        "{short name}", short_name(workspace / "long folder name")
    )
    host = WorkspaceReader(workspace)

    answers = {
        name: _answer(lambda call=call: call(runner, host, client_path))
        for name, call in _SURFACES.items()
    }

    assert answers == _PATHS[path]


@pytest.mark.parametrize(
    ("surface", "owner", "check", "path", "answer"),
    [
        ("host stat", WorkspaceReader, "_resolve", "empty/data.json", "404"),
        ("host list", WorkspaceReader, "_resolve", "empty", "404"),
        ("host read", WorkspaceReader, "_resolve", "empty/data.json", "404"),
        ("runner download", CallerProcessFilesystem, "_resolve", "empty/data.json", None),
        ("helper read", os_env, "_assert_read_allowed", "empty/data.json", "OSError"),
    ],
)
def test_a_folder_swapped_for_a_junction_after_the_check_is_refused(
    workspace: Path,
    runner: CallerProcessFilesystem,
    monkeypatch: pytest.MonkeyPatch,
    surface: str,
    owner: Any,
    check: str,
    path: str,
    answer: str | None,
) -> None:
    folder = workspace / "empty"
    original = getattr(owner, check)

    def swap(*args: Any, **kwargs: Any) -> Any:
        checked = original(*args, **kwargs)
        if not folder.is_junction():
            convert_to_junction(folder, workspace.parent / "outside")
        return checked

    monkeypatch.setattr(owner, check, swap)
    host = WorkspaceReader(workspace)

    refused = _answer(lambda: _SURFACES[surface](runner, host, path))

    assert refused == (answer or "FilesystemPathNotFound")
    assert folder.is_junction()


# The confined calls themselves, on a path whose folder was swapped after it was resolved.
_CALLS: dict[str, Callable[[Path], object]] = {
    "stat": lambda folder: confined_fs.stat(folder / "data.json"),
    "lstat": lambda folder: confined_fs.lstat(folder / "data.json"),
    "listing_lstat": lambda folder: confined_fs.listing_lstat(folder / "data.json"),
    "listdir": lambda folder: confined_fs.listdir(folder),
    "open_read": lambda folder: confined_fs.open_read(folder / "data.json", os.O_RDONLY),
}


@pytest.mark.parametrize("call", _CALLS)
def test_a_confined_call_never_follows_a_swapped_folder(workspace: Path, call: str) -> None:
    folder = (workspace / "empty").resolve()
    convert_to_junction(folder, workspace.parent / "outside")

    with pytest.raises(OSError, match="link or reparse point"):
        _CALLS[call](folder)
    assert list(confined_fs.walk(str(folder))) == []


@pytest.mark.parametrize("name", ["empty", "node_modules"])
@pytest.mark.parametrize("describes_links", [False, True])
def test_a_folder_swapped_during_the_walk_is_matched_but_not_entered(
    workspace: Path, name: str, describes_links: bool
) -> None:
    """``node_modules`` is walked last, so its swap happens long before it is entered."""

    def descend(path: str) -> bool:
        if path == name:
            convert_to_junction(workspace / name, workspace.parent / "outside")
        return True

    def describe_link(path: str, own: os.stat_result) -> FilesystemEntry:
        return FilesystemEntry(id=path, name=path, path=path, type="symlink")

    entries, truncated = walk_search(
        workspace,
        "",
        [],
        [],
        50,
        budget=1000,
        descend=descend,
        describe_link=describe_link if describes_links else None,
    )

    link = "symlink" if describes_links else None
    assert (workspace / name).is_junction()
    assert not truncated
    assert {entry.path: entry.type for entry in entries} == {
        "empty": "directory",
        "node_modules": "directory",
        name: link or "directory",
        "long folder name": "directory",
        "long folder name/data.json": "file",
        "out": link or "file",
    }


@pytest.mark.parametrize(
    ("path", "confined", "unconfined"),
    [
        ("{root}\\long folder name\\data.json", "long folder name/data.json", None),
        ("{root}/long folder name/data.json", "long folder name/data.json", None),
        ("{root}\\out\\data.json", None, "../outside/data.json"),
        ("{root}\\..\\outside\\data.json", None, "../outside/data.json"),
        # A root without a drive names no one location, so neither environment serves it.
        ("\\data.json", None, None),
    ],
)
def test_a_browse_path_is_authorized_where_it_really_leads(
    workspace: Path, path: str, confined: str | None, unconfined: str | None
) -> None:
    grant = ReachableRoot(path=workspace.resolve(), access="write", origin="cwd", kind="tree")
    absolute = path.replace("{root}", str(workspace))

    for is_unconfined, expected in ((False, confined), (True, unconfined or confined)):
        if expected is None:
            with pytest.raises(PathUnreachable) as refused:
                resolve_browse_target(absolute, [grant], unconfined=is_unconfined)
            # The filesystem root an unconfined environment has is not one of its grants.
            assert refused.value.reachable_roots == [str(grant.path)]
        else:
            target = resolve_browse_target(absolute, [grant], unconfined=is_unconfined)
            assert target == (workspace / expected).resolve()


def _tree(path: Path) -> ReachableRoot:
    return ReachableRoot(path=path, access="write", origin="cwd", kind="tree")


@pytest.fixture
def drive(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The root of the drive tmp_path is on, while this process stands in a folder of it."""
    monkeypatch.chdir(workspace)
    return Path(workspace.resolve().anchor)


@pytest.fixture
def drive_runner(drive: Path) -> CallerProcessFilesystem:
    """A confined runner whose workspace is the drive. It only resolves: it has no helper."""
    environment: Any = SimpleNamespace(cwd=str(drive), sandbox=None)
    return CallerProcessFilesystem(environment)


@pytest.mark.parametrize("unconfined", [False, True])
@pytest.mark.parametrize("suffix", ["", "..", "..\\..", "folder\\.."])
def test_a_drive_root_is_not_the_current_folder_of_that_drive(
    drive: Path, unconfined: bool, suffix: str
) -> None:
    grants = [] if unconfined else [_tree(drive)]

    target = resolve_browse_target(f"{drive}{suffix}", grants, unconfined=unconfined)

    assert str(target) == str(drive)
    assert target.is_absolute()


def test_a_lowercase_drive_letter_reaches_the_same_file(workspace: Path, drive: Path) -> None:
    file = workspace.resolve() / "long folder name" / "data.json"
    lowercase = str(drive).lower() + str(file)[len(str(drive)) :]

    assert str(resolve_browse_target(lowercase, [], unconfined=True)) == str(file)
    # A confined environment still reaches only what it was granted.
    with pytest.raises(PathUnreachable):
        resolve_browse_target(lowercase, [], unconfined=False)


def test_a_drive_letter_that_leads_elsewhere_gives_no_new_reach(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A mapped drive's real path is a folder; its root is not taken for that folder."""
    monkeypatch.setattr(confined_fs.os.path, "realpath", lambda path: "C:\\elsewhere")

    assert str(confined_fs.unconfined_root("s:/a.txt").path) == "s:\\"


def test_a_share_root_keeps_its_separator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox.os.path, "realpath", os.path.normpath)
    monkeypatch.setattr(sandbox, "has_unresolved_symlink", lambda path: False)
    share = "\\\\server\\share\\"
    prefix = sandbox.containment_prefix(share)

    assert sandbox.contained_realpath(share, prefix) == share
    assert sandbox.contained_realpath(share + "folder\\..", prefix) == share
    assert sandbox.contained_realpath(share + "folder\\", prefix) == share + "folder"
    assert sandbox.contained_realpath("\\\\server\\share2\\", prefix) is None


def test_a_link_to_the_drive_root_leads_to_the_root(
    workspace: Path, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No real link: whatever cleans up tmp_path later must never find one to a drive."""
    link, grant = str(workspace / "root"), _tree(workspace.resolve())
    real = {link: str(drive), str(drive): str(drive)}
    monkeypatch.setattr(sandbox.os.path, "realpath", real.__getitem__)

    assert str(resolve_browse_target(link, [], unconfined=True)) == str(drive)
    with pytest.raises(PathUnreachable):
        resolve_browse_target(link, [grant], unconfined=False)


def test_a_workspace_that_is_a_drive_is_not_left(
    workspace: Path, drive: Path, drive_runner: CallerProcessFilesystem
) -> None:
    # A letter nothing is mounted on stands in for another drive.
    other = next(f"{letter}:" for letter in "QRTUVWXY" if not os.path.exists(f"{letter}:\\"))
    (workspace / "other").mkdir()
    convert_to_junction(workspace / "other", Path(f"{other}\\folder"))
    inside = workspace.resolve().relative_to(drive).as_posix()
    escapes = [
        "..\\folder",
        f"{other}\\",
        f"{other}/folder",
        f"{other}folder",
        f"{drive.drive}folder",
        drive.drive,
        "\\folder",
        f"{drive}..\\{other}\\",
        f"{drive}..\\{other}\\folder",
        f"\\\\?\\{other}\\folder",
        f"{inside}/other",
        f"{inside}/other/data.json",
        f"{workspace}\\other\\data.json",
    ]

    served = []
    for path in escapes:
        try:
            served.append((path, drive_runner._resolve(path)))
        except (InvalidPath, PathUnreachable):
            continue
    os.rmdir(workspace / "other")  # the link itself, so none to another drive stays behind

    assert served == []
    assert drive_runner._resolve("") == drive
    assert drive_runner._resolve("file.txt") == drive / "file.txt"
    assert drive_runner._resolve(f"{inside}/empty") == workspace.resolve() / "empty"


@pytest.mark.parametrize("unconfined", [False, True])
def test_a_change_may_target_a_file_below_a_drive_root_but_not_the_root(
    drive: Path, drive_runner: CallerProcessFilesystem, unconfined: bool
) -> None:
    """Only the target is resolved here; nothing is written or deleted."""
    drive_runner._unconfined = unconfined

    for root in (str(drive), f"{drive}folder\\.."):
        with pytest.raises(InvalidPath, match="root of a drive"):
            drive_runner._write_route(root)
    assert drive_runner._write_route(f"{drive}file.txt") == (f"{drive}file.txt", None)
    assert drive_runner._write_route("file.txt") == ("file.txt", None)


@pytest.mark.parametrize("name", ["...", " ", ". .", "::$INDEX_ALLOCATION"])
def test_a_drive_root_under_another_name_is_no_target_for_a_change(
    drive: Path, drive_runner: CallerProcessFilesystem, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Windows resolves these to the root; a drive or share that does not answer cannot."""
    with pytest.raises(InvalidPath, match="root of a drive"):
        drive_runner._write_route(f"{drive}{name}")

    monkeypatch.setattr(sandbox.os.path, "realpath", os.path.normpath)
    with pytest.raises(InvalidPath, match="root of a drive"):
        drive_runner._write_route(f"{drive}{name}")
    assert drive_runner._write_route(f"{drive}.env") == (f"{drive}.env", None)


def test_a_recursive_change_to_a_drive_workspace_looks_for_harness_files(
    drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    walked = []

    def walk(top: str) -> Iterator[tuple[str, list[str], list[str]]]:
        walked.append(top)
        yield str(drive / ".claude"), [], ["settings.json"]

    monkeypatch.setattr(os, "walk", walk)

    refusal = harness_config_write_refusal(drive, drive, "", follow_leaf=False, recursive=True)

    assert walked == [str(drive)]
    assert refusal is not None
    assert refusal[0] == "harness_config"
