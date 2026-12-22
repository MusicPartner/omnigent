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
from typing import Any

import pytest

from omnigent._fork import confined_fs
from omnigent.entities.environment_filesystem import (
    FilesystemEntry,
    PathUnreachable,
    ResourceError,
)
from omnigent.inner import os_env
from omnigent.inner.datamodel import OSEnvSandboxSpec, OSEnvSpec
from omnigent.inner.sandbox import ReachableRoot
from omnigent.runner.environment_filesystem import CallerProcessFilesystem, resolve_browse_target
from omnigent.stores.space_store import CorruptData, InvalidInput, NotFound
from omnigent.stores.space_store.local import LocalSpaceFiles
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
    "space read": lambda _, host, path: LocalSpaceFiles(
        host._root, host._root, create_root=False
    ).read_json(path),
}


def _answer(call: Callable[[], object]) -> str:
    """``served``, or the refusal; whatever is served never holds the outside secret."""
    try:
        result = call()
    except WorkspaceReaderError as exc:
        return str(exc.status)
    except (ResourceError, InvalidInput, NotFound, CorruptData, OSError) as exc:
        return type(exc).__name__
    assert "secret" not in repr(result)
    return _SERVED


_REFUSED = {
    **dict.fromkeys(("host stat", "host link", "host list", "host read"), "400"),
    **dict.fromkeys((name for name in _SURFACES if name.startswith("runner")), "InvalidPath"),
    "helper read": "OSError",
    "space read": "InvalidInput",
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
    # The space store joins a same-drive name onto its own root, so it stays inside.
    "{drive}": _REFUSED | {"space read": "PermissionError"},
    "{drive}data.json": _REFUSED | {"space read": "NotFound"},
    "\\data.json": _REFUSED,
    "/data.json": _REFUSED,
    "\\\\?\\{drive}\\data.json": _REFUSED,
    "\\\\.\\pipe\\data.json": _REFUSED,
    "\\\\server\\share\\data.json": _REFUSED | _UNREACHABLE,
    # The space store reads the empty device.
    "NUL": _REFUSED | {"space read": "CorruptData"},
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
