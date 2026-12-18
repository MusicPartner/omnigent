"""Runner environment filesystem confinement against Windows drive paths and junctions.

``C:name`` and ``C:`` are not ``isabs``, and a junction is not ``islink``, so the
runner listed, stat'ed and searched outside the environment root through them
while read and write refused. Every operation now refuses a rooted relative path
and a junction out of the root, and follows a junction inside the root the way
POSIX follows a symlink there.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from omnigent.entities.environment_filesystem import (
    FilesystemPathNotFound,
    InvalidPath,
    PathUnreachable,
    ResourceError,
    TextEditRequest,
)
from omnigent.inner.datamodel import OSEnvSandboxSpec, OSEnvSpec
from omnigent.inner.os_env import OSEnvironment, create_os_environment
from omnigent.runner import environment_filesystem
from omnigent.runner.environment_filesystem import CallerProcessFilesystem

_SECRET = "outside-secret"
_ROOTED = ["C:", "C:name", "c:name", "C:/x", "/x", "\\x", "\\\\?\\C:\\x", "\\\\.\\pipe\\x"]
_windows_only = pytest.mark.skipif(os.name != "nt", reason="drive-relative paths and junctions")


@_windows_only
@pytest.mark.parametrize(
    "path", [*_ROOTED, "\\\\server\\share\\x", "//server/share/x", "a/../C:x", "a\\..\\c:x"]
)
def test_relative_validation_refuses_drive_share_device_and_root_prefixes(path: str) -> None:
    with pytest.raises(InvalidPath):
        environment_filesystem._validate_path(path)


@_windows_only
def test_relative_validation_keeps_plain_relative_paths_with_forward_slashes() -> None:
    assert environment_filesystem._validate_path("a\\b/../c.txt") == "a/c.txt"
    assert environment_filesystem._validate_path("name:stream") == "name:stream"


@pytest.mark.parametrize(
    ("path", "absolute"),
    [
        ("C:\\work", True),
        ("C:/work", True),
        ("\\\\server\\share\\x", True),
        ("//server/share", True),
        ("C:", False),
        ("C:work", False),
        ("/work", False),
        ("\\work", False),
        ("\\\\?\\C:\\work", False),
        ("//?/C:/work", False),
        ("\\\\.\\pipe\\x", False),
        ("//server", False),
    ],
)
def test_only_full_drive_and_share_paths_take_the_windows_browse_route(
    monkeypatch: pytest.MonkeyPatch, path: str, absolute: bool
) -> None:
    monkeypatch.setattr(environment_filesystem, "IS_WINDOWS", True)

    assert environment_filesystem.is_absolute_request(path) is absolute


def _junction(link: Path, target: Path) -> None:
    import _winapi

    _winapi.CreateJunction(str(target), str(link))  # type: ignore[attr-defined]


@pytest.fixture
def layout(tmp_path: Path) -> Path:
    """``workspace/`` with ``out`` -> ``outside/`` and ``in`` -> ``workspace/inner/``."""
    workspace = tmp_path / "workspace"
    (workspace / "inner").mkdir(parents=True)
    (workspace / "inner" / "a.txt").write_text("alpha")
    (workspace / "name").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text(_SECRET)
    if os.name == "nt":
        _junction(workspace / "out", outside)
        _junction(workspace / "in", workspace / "inner")
    else:
        (workspace / "out").symlink_to(outside)
        (workspace / "in").symlink_to(workspace / "inner")
    return tmp_path


def _environment(workspace: Path, *, confined: bool = False) -> OSEnvironment:
    environment = create_os_environment(
        OSEnvSpec(type="caller_process", cwd=str(workspace), sandbox=OSEnvSandboxSpec(type="none"))
    )
    assert environment is not None
    if confined:
        environment.sandbox = replace(environment.sandbox, active=True)
    return environment


@pytest.fixture
def filesystem(layout: Path) -> Iterator[CallerProcessFilesystem]:
    environment = _environment(layout / "workspace")
    try:
        yield CallerProcessFilesystem(environment)
    finally:
        environment.close()


@pytest.mark.parametrize(("is_windows", "target"), [(True, "inner"), (False, "in")])
def test_only_windows_hands_the_helper_the_resolved_relative_target(
    filesystem: CallerProcessFilesystem,
    monkeypatch: pytest.MonkeyPatch,
    is_windows: bool,
    target: str,
) -> None:
    # Off Windows the helper gets the requested path, as upstream does.
    monkeypatch.setattr(environment_filesystem, "IS_WINDOWS", is_windows)

    assert filesystem._target("in") == (target, "in")


@pytest.mark.asyncio
@pytest.mark.parametrize("is_windows", [True, False])
async def test_only_windows_refuses_to_stat_through_a_link_out_of_the_root(
    filesystem: CallerProcessFilesystem, monkeypatch: pytest.MonkeyPatch, is_windows: bool
) -> None:
    monkeypatch.setattr(environment_filesystem, "IS_WINDOWS", is_windows)
    stat_targets: list[str] = []

    async def helper_stat(target: str) -> dict[str, object]:
        stat_targets.append(target)
        return {"s": 1, "m": 0, "d": False, "l": False}

    monkeypatch.setattr(filesystem, "_helper_stat", helper_stat)

    if is_windows:
        with pytest.raises(InvalidPath):
            await filesystem.stat("out/secret.txt")
        assert stat_targets == []
    else:
        assert (await filesystem.stat("out/secret.txt")).path == "out/secret.txt"
        assert stat_targets == ["out/secret.txt"]


@_windows_only
@pytest.mark.asyncio
@pytest.mark.parametrize("path", _ROOTED)
async def test_rooted_relative_paths_are_refused_by_stat(
    filesystem: CallerProcessFilesystem, path: str
) -> None:
    with pytest.raises(InvalidPath):
        await filesystem.stat(path)


@_windows_only
@pytest.mark.asyncio
@pytest.mark.parametrize("path", [p for p in _ROOTED if p != "C:/x"])
async def test_rooted_relative_paths_are_refused_by_listing_and_search(
    filesystem: CallerProcessFilesystem, path: str
) -> None:
    with pytest.raises(InvalidPath):
        await filesystem.list_dir(path)
    with pytest.raises(InvalidPath):
        await filesystem.search_files("x", path=path)


@_windows_only
@pytest.mark.asyncio
async def test_a_full_drive_path_outside_a_confined_environment_is_unreachable(
    layout: Path,
) -> None:
    environment = _environment(layout / "workspace", confined=True)
    try:
        filesystem = CallerProcessFilesystem(environment)
        with pytest.raises(PathUnreachable):
            await filesystem.list_dir(str(layout / "outside").replace("\\", "/"))
    finally:
        environment.close()


@_windows_only
@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["out", "OUT", "out\\", "in/../out"])
async def test_a_junction_out_of_the_root_is_not_listed(
    filesystem: CallerProcessFilesystem, path: str
) -> None:
    with pytest.raises(InvalidPath):
        await filesystem.list_dir(path)


@_windows_only
@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["out/secret.txt", "Out\\secret.txt"])
async def test_a_junction_out_of_the_root_is_not_stat_read_or_downloaded(
    filesystem: CallerProcessFilesystem, path: str
) -> None:
    with pytest.raises(InvalidPath):
        await filesystem.stat(path)
    with pytest.raises(FilesystemPathNotFound):
        await filesystem.read(path)
    with pytest.raises(InvalidPath):
        await filesystem.open_download(path)


@_windows_only
@pytest.mark.asyncio
async def test_a_junction_out_of_the_root_is_not_written_edited_or_deleted_through(
    filesystem: CallerProcessFilesystem, layout: Path
) -> None:
    secret = layout / "outside" / "secret.txt"

    with pytest.raises(FilesystemPathNotFound):
        await filesystem.write("out/secret.txt", b"overwritten")
    with pytest.raises(FilesystemPathNotFound):
        await filesystem.write("out/new.txt", b"planted")
    with pytest.raises(FilesystemPathNotFound):
        await filesystem.edit_text(
            "out/secret.txt", TextEditRequest(old_text=_SECRET, new_text="edited")
        )
    with pytest.raises((InvalidPath, ResourceError)):
        await filesystem.delete("out/secret.txt")

    assert secret.read_text() == _SECRET
    assert not (layout / "outside" / "new.txt").exists()
    deleted = await filesystem.delete("out", recursive=True)
    assert deleted.type == "symlink"
    assert secret.read_text() == _SECRET


@_windows_only
@pytest.mark.asyncio
async def test_search_neither_starts_in_nor_walks_into_a_junction_out_of_the_root(
    filesystem: CallerProcessFilesystem, layout: Path
) -> None:
    with pytest.raises(InvalidPath):
        await filesystem.search_files("secret", path="out")
    entries, _ = await filesystem.search_files("secret")
    assert entries == []

    # A junction named like a deferred dependency folder is not walked in pass two.
    _junction(layout / "workspace" / "node_modules", layout / "outside")
    entries, _ = await filesystem.search_files("secret")
    assert entries == []


@_windows_only
@pytest.mark.asyncio
async def test_nested_listing_names_entries_and_pages_with_forward_slashes(
    filesystem: CallerProcessFilesystem, layout: Path
) -> None:
    nested = layout / "workspace" / "name" / "deeper"
    nested.mkdir()
    for file_name in ("one.txt", "two.txt"):
        (nested / file_name).write_text("x")

    first = await filesystem.list_dir("name\\deeper", limit=1, order="asc")
    assert [entry.path for entry in first.data] == ["name/deeper/one.txt"]
    assert (await filesystem.stat("name\\deeper\\one.txt")).path == "name/deeper/one.txt"
    for cursor in ("name/deeper/one.txt", "name\\deeper\\one.txt"):
        second = await filesystem.list_dir("name/deeper", limit=1, order="asc", after=cursor)
        assert [entry.path for entry in second.data] == ["name/deeper/two.txt"]


@_windows_only
@pytest.mark.asyncio
async def test_a_junction_inside_the_root_behaves_like_a_posix_symlink_there(
    filesystem: CallerProcessFilesystem, layout: Path
) -> None:
    listed = await filesystem.list_dir("in")
    assert [entry.path for entry in listed.data] == ["in/a.txt"]
    entry = await filesystem.stat("in/a.txt")
    assert (entry.type, entry.bytes) == ("file", 5)
    assert (await filesystem.read("in/a.txt")).data == b"alpha"
    handle, _, size = await filesystem.open_download("in/a.txt")
    with handle:
        assert (handle.read(), size) == (b"alpha", 5)

    await filesystem.write("in/b.txt", b"beta")
    await filesystem.edit_text("in/b.txt", TextEditRequest(old_text="beta", new_text="gamma"))
    assert (layout / "workspace" / "inner" / "b.txt").read_text() == "gamma"

    scoped, _ = await filesystem.search_files("a.txt", path="in")
    assert [found.path for found in scoped] == ["a.txt"]
    # Like os.walk past a symlinked dir, the walk from the root does not enter it.
    walked, _ = await filesystem.search_files("a.txt")
    assert [found.path for found in walked] == ["inner/a.txt"]


@_windows_only
@pytest.mark.parametrize("operation", ["read", "edit"])
def test_helper_returns_confined_open_error(
    filesystem: CallerProcessFilesystem,
    layout: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    from omnigent.inner import os_env, windows_os_text
    from omnigent.windows_reparse import GENERIC_READ, GENERIC_WRITE, LinkComponentError

    workspace = layout / "workspace"
    target = workspace / "name" / "data.txt"
    target.write_bytes(b"old")
    refusal = LinkComponentError("name")

    def refuse(path: Path, access: int) -> int:
        assert path == target
        assert access == (GENERIC_READ | GENERIC_WRITE if operation == "edit" else GENERIC_READ)
        raise refusal

    monkeypatch.setattr(windows_os_text, "open_resolved", refuse)
    result = os_env._handle_helper_request(
        request={"op": operation, "path": "name/data.txt", "oldText": "old", "newText": "new"},
        cwd=workspace,
        shell_path="cmd.exe",
        sandbox=filesystem._os_env.sandbox,
    )
    assert result == {"error": str(refusal)}
    assert target.read_bytes() == b"old"


@_windows_only
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation", ["list_dir", "stat", "search_files", "read", "write", "os_read", "os_write"]
)
async def test_swapped_directory_is_not_used(
    filesystem: CallerProcessFilesystem,
    layout: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    from omnigent.inner import os_env
    from tests._helpers.windows_reparse_points import convert_to_junction

    workspace = layout / "workspace"
    outside = layout / "outside"
    directory = workspace / "name"
    path = "name/secret.txt"
    environment = filesystem._os_env
    owner, hook = (
        (environment, "launch_command")
        if operation in {"list_dir", "stat", "search_files"}
        else (
            os_env,
            "_assert_write_allowed" if operation.endswith("write") else "_assert_read_allowed",
        )
    )
    if owner is os_env:

        def request(payload: os_env.OpRequest) -> os_env.OpResult:
            try:
                return os_env._handle_helper_request(
                    request=payload,
                    cwd=workspace,
                    shell_path="cmd.exe",
                    sandbox=environment.sandbox,
                )
            except OSError as exc:
                return {"error": str(exc)}

        monkeypatch.setattr(environment._helper, "request", request)
    original = getattr(owner, hook)

    def swap(*args: object, **kwargs: object) -> object:
        result = original(*args, **kwargs)
        convert_to_junction(directory, outside)
        return result

    monkeypatch.setattr(owner, hook, swap)
    if operation.startswith("os_"):
        result = (
            await environment.read(path)
            if operation == "os_read"
            else await environment.write(path, "changed")
        )
        assert "error" in result
    elif operation == "search_files":
        entries, _ = await filesystem.search_files("secret", path="name")
        assert not entries
    else:
        with pytest.raises((FilesystemPathNotFound, ResourceError)):
            if operation == "write":
                await filesystem.write(path, b"changed")
            else:
                await getattr(filesystem, operation)("name" if operation == "list_dir" else path)
    assert directory.is_junction()
    assert (outside / "secret.txt").read_text() == _SECRET
