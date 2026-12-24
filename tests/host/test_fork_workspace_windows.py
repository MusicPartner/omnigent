"""The host workspace on Windows: owned search and Git children, and listing paths.

The runner's children (Git, ripgrep, the content search script) live in a
kill-on-close job on Windows, so killing one ends its descendants too, and a
descendant can't leave the job. Listings name entries with "/" on every host
and stay confined to the workspace.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from typing import Any

import psutil
import pytest
from connectrpc.code import Code
from connectrpc.errors import ConnectError

from omnigent.api.workspace.v1alpha1.workspace_pb2 import (
    FILE_SEARCH_MODE_SUBSTRING,
    FILE_SEARCH_SOURCE_WORKING_TREE,
    SearchFilesRequest,
    SearchTextRequest,
    SearchTextResponse,
)
from omnigent.host.workspace_git import runner
from omnigent.host.workspace_search import search_files, search_text
from omnigent.workspace_fs import WorkspaceReader, WorkspaceReaderError

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")

# Starts a grandchild that sleeps, prints its id, then sleeps itself.
_PARENT = textwrap.dedent(
    """
    import subprocess, sys, time
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    print(child.pid, flush=True)
    time.sleep(60)
    """
)

# Asks to start a sleeping grandchild outside the job, then prints its id or "refused".
_BREAKAWAY = textwrap.dedent(
    """
    import subprocess, sys, time
    try:
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            creationflags=subprocess.CREATE_BREAKAWAY_FROM_JOB,
        )
    except OSError:
        print("refused", flush=True)
    else:
        print(child.pid, flush=True)
    time.sleep(60)
    """
)


async def _start(script: str, tmp_path: Path) -> runner.OwnedProcess:
    return await runner.start_owned_process(
        [sys.executable, "-I", "-c", script], cwd=tmp_path, env=dict(os.environ)
    )


@windows_only
async def test_closing_a_child_ends_the_descendants_it_started(tmp_path: Path) -> None:
    process = await _start(_PARENT, tmp_path)
    grandchild = psutil.Process(int(await process.stdout.readline()))

    await process.close()

    grandchild.wait(timeout=10)  # raises TimeoutExpired if it outlived the job
    assert process.returncode is not None


@windows_only
async def test_a_child_runs_only_once_it_is_in_its_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow job assignment can't let a descendant start outside the job."""
    from omnigent.host import windows_owned_process

    assign = windows_owned_process.contain_process_tree

    def slow_assign(pid: int) -> Any:
        time.sleep(0.5)  # long enough for a running child to start its grandchild
        return assign(pid)

    monkeypatch.setattr(windows_owned_process, "contain_process_tree", slow_assign)
    process = await _start(_PARENT, tmp_path)
    grandchild = psutil.Process(int(await process.stdout.readline()))
    try:
        await process.close()
        grandchild.wait(timeout=10)  # raises TimeoutExpired if it started outside the job
    finally:
        with contextlib.suppress(psutil.Error):
            grandchild.kill()


@windows_only
async def test_a_child_that_cannot_join_its_job_never_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.host import windows_owned_process

    def refuse(pid: int) -> Any:
        time.sleep(0.5)  # a running child would have started by now
        raise OSError("no job")

    monkeypatch.setattr(windows_owned_process, "contain_process_tree", refuse)
    marker = tmp_path / "ran"

    with pytest.raises(OSError, match="no job"):
        await _start(f"open({str(marker)!r}, 'w').close()", tmp_path)
    time.sleep(0.5)

    assert not marker.exists()


@windows_only
async def test_a_killed_child_reports_it_was_killed(tmp_path: Path) -> None:
    """As on POSIX (-SIGKILL), so a killed Git is never read as a success."""
    running = await _start("import time; time.sleep(60)", tmp_path)
    stopped_early = await _start("import time; time.sleep(60)", tmp_path)
    finished = await _start("raise SystemExit(3)", tmp_path)

    stopped_early.kill()
    await stopped_early.exited()
    await finished.exited()

    assert await running.close() == -9
    assert await stopped_early.close() == -9
    assert await finished.close() == 3


@windows_only
async def test_a_descendant_asking_to_break_away_still_ends_with_the_job(tmp_path: Path) -> None:
    """Windows refuses the breakaway, or (inside an outer job) keeps the grandchild in ours."""
    process = await _start(_BREAKAWAY, tmp_path)
    line = (await process.stdout.readline()).strip()
    grandchild = None if line == b"refused" else psutil.Process(int(line))

    await process.close()

    if grandchild is not None:
        grandchild.wait(timeout=10)  # raises TimeoutExpired if it left the job


@windows_only
async def test_a_child_reads_its_input_and_reports_its_exit_status(tmp_path: Path) -> None:
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    process = await runner.start_owned_process(
        [git, "hash-object", "--stdin"], cwd=tmp_path, env=dict(os.environ), stdin=b"hello"
    )
    try:
        output = await process.stdout.read()
        await process.exited()
    finally:
        returncode = await process.close()

    assert (output.strip(), returncode) == (b"b6fc4c620b67d95f953a5c1c1230aaab5db5a1b0", 0)
    assert runner.runs_on_this_host()


@windows_only
async def test_a_git_call_past_its_deadline_ends_with_its_descendants(tmp_path: Path) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    marker = tmp_path / "sleeper.pid"
    python = sys.executable.replace("\\", "/")
    # A shell alias: Git starts sh, which starts Python, which records its id and sleeps.
    record = f"open({marker.as_posix()!r}, 'w').write(str(os.getpid()))"
    alias = f'!"{python}" -c "import os, time; {record}; time.sleep(60)"'
    repository = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    subprocess.run(["git", "-C", str(repository), "config", "alias.sleep", alias], check=True)
    started = asyncio.get_running_loop().time()

    with pytest.raises(runner.GitError) as stopped:
        await runner._run(
            repository,
            ["sleep"],
            deadline=runner.Deadline(5),
            slots=[runner._host_semaphore()],
        )

    assert stopped.value.problem is runner.GitProblem.TIMEOUT
    assert asyncio.get_running_loop().time() - started < 15
    sleeper = int(marker.read_text())
    with contextlib.suppress(psutil.NoSuchProcess):
        psutil.Process(sleeper).wait(timeout=10)  # TimeoutExpired if it outlived Git


def _workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    (root / "src" / "deep" / "leaf").mkdir(parents=True)
    (root / "src" / "main.py").write_text("")
    (tmp_path / "outside.txt").write_text("secret")
    return root


def test_a_subfolder_listing_names_entries_with_forward_slashes(tmp_path: Path) -> None:
    reader = WorkspaceReader(_workspace(tmp_path))

    page = reader.list_directory(
        "src", limit=10, after=None, collapse_single_child_directories=True
    )

    assert [(e["path"], e.get("leaf_directory_path")) for e in page.data] == [
        ("src/deep", "src/deep/leaf"),
        ("src/main.py", None),
    ]
    assert [e["path"] for e in reader.list_directory("src/deep", limit=10, after=None).data] == [
        "src/deep/leaf"
    ]


def test_a_stat_names_a_path_as_its_parents_listing_does(tmp_path: Path) -> None:
    reader = WorkspaceReader(_workspace(tmp_path))
    listed = reader.list_directory("src/deep", limit=10, after=None).data

    described, is_link = reader.stat_entry("src/deep/leaf")

    assert (described, is_link) == (listed[0], False)


@pytest.mark.parametrize(
    "escape",
    [
        "..",
        "../outside.txt",
        pytest.param("..\\outside.txt", marks=windows_only),
        "up",
        "up/outside.txt",
    ],
)
def test_a_listing_refuses_paths_that_leave_the_workspace(tmp_path: Path, escape: str) -> None:
    root = _workspace(tmp_path)
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(tmp_path), str(root / "up"))  # needs no symlink privilege
    else:
        (root / "up").symlink_to("..")
    reader = WorkspaceReader(root)

    with pytest.raises(WorkspaceReaderError) as refused:
        reader.list_directory(escape, limit=10, after=None)
    assert refused.value.status == 400


def test_a_listing_refuses_an_absolute_path(tmp_path: Path) -> None:
    reader = WorkspaceReader(_workspace(tmp_path))

    with pytest.raises(WorkspaceReaderError) as refused:
        reader.list_directory(str(tmp_path), limit=10, after=None)
    assert refused.value.status == 400


def _junction_workspace(tmp_path: Path) -> Path:
    """A workspace whose ``j`` is a junction to a folder outside it holding a secret."""
    import _winapi

    root = tmp_path / "ws"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "outsidesecret.txt").write_text("PASSWORD=hunter2\n")
    (outside / "sub").mkdir()
    (outside / "sub" / "outsidesecret.txt").write_text("PASSWORD=hunter2\n")
    (root / "inside.txt").write_text("nothing here\n")
    _winapi.CreateJunction(str(outside), str(root / "j"))
    return root


def _secret_paths(paths: list[str]) -> list[str]:
    return [path for path in paths if "outsidesecret" in path]


@windows_only
@pytest.mark.parametrize(
    "fields",
    [{"path": "j"}, {"include_directories": ["j"]}, {"include_directories": ["j/sub"]}],
    ids=["path", "include", "beneath"],
)
async def test_a_file_search_refuses_a_scope_through_a_junction(
    tmp_path: Path, fields: dict[str, Any]
) -> None:
    request = SearchFilesRequest(
        query="secret",
        mode=FILE_SEARCH_MODE_SUBSTRING,
        source=FILE_SEARCH_SOURCE_WORKING_TREE,
        **fields,
    )

    with pytest.raises(ConnectError) as refused:
        await search_files(_junction_workspace(tmp_path), request)
    assert refused.value.code is Code.INVALID_ARGUMENT


@windows_only
async def test_a_file_search_never_walks_into_a_junction(tmp_path: Path) -> None:
    request = SearchFilesRequest(
        query="secret",
        mode=FILE_SEARCH_MODE_SUBSTRING,
        source=FILE_SEARCH_SOURCE_WORKING_TREE,
        include_git_ignored=True,
    )

    response = await search_files(_junction_workspace(tmp_path), request)

    assert _secret_paths([result.entry.path for result in response.results]) == []


@windows_only
@pytest.mark.skipif(shutil.which("rg") is None, reason="needs ripgrep")
async def test_a_text_search_never_reads_through_a_junction(tmp_path: Path) -> None:
    root = _junction_workspace(tmp_path)

    with pytest.raises(ConnectError) as refused:
        await _search_text(root, include_directories=["j"])
    unscoped = await _search_text(root)

    assert refused.value.code is Code.INVALID_ARGUMENT
    assert [m.line for r in unscoped for m in r.matches] == []


@windows_only
@pytest.mark.parametrize("operation", ["names", "contents"])
async def test_search_refuses_swapped_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    from omnigent.host import workspace_search
    from tests._helpers.windows_reparse_points import convert_to_junction

    root = tmp_path / "workspace"
    scope = root / "scope"
    scope.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("hunter2")
    validate = workspace_search.real_directory

    def swap(root: Path, path: str, field: str) -> bool:
        valid = validate(root, path, field)
        if path == "scope":
            convert_to_junction(scope, outside)
        return valid

    monkeypatch.setattr(workspace_search, "real_directory", swap)
    if operation == "names":
        response = await search_files(
            root,
            SearchFilesRequest(
                path="scope",
                query="secret",
                mode=FILE_SEARCH_MODE_SUBSTRING,
                source=FILE_SEARCH_SOURCE_WORKING_TREE,
                include_git_ignored=True,
            ),
        )
        assert not response.results
    else:
        responses = await _search_text(root, include_directories=["scope"])
        assert not any(response.matches for response in responses)
    assert scope.is_junction()


async def _search_text(root: Path, **fields: Any) -> list[SearchTextResponse]:
    request = SearchTextRequest(query="hunter2", **fields)
    return [response async for response in search_text(root, request)]


@windows_only
def test_a_junction_is_stated_and_read_as_a_link(tmp_path: Path) -> None:
    reader = WorkspaceReader(_junction_workspace(tmp_path))

    described, is_link = reader.stat_entry("j")
    text = reader.read_link_text("j")

    entries = reader.list_directory("", limit=10, after=None).data
    junction = next(entry for entry in entries if entry["name"] == "j")
    assert (described["name"], is_link) == ("j", True)
    assert (junction["type"], junction["bytes"]) == ("directory", None)
    assert text.rstrip(b"\\").endswith(b"outside")


@windows_only
def test_workspace_read_maps_confined_open_refusal_to_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent._fork import confined_fs
    from omnigent.windows_reparse import LinkComponentError

    scope = tmp_path / "sub"
    scope.mkdir()
    (scope / "data.txt").write_text("inside")
    reader = WorkspaceReader(tmp_path)

    def refuse(path: Path, _flags: int) -> int:
        assert path == scope / "data.txt"
        raise LinkComponentError("sub")

    monkeypatch.setattr(confined_fs, "open_read", refuse)
    with pytest.raises(WorkspaceReaderError) as refused:
        reader.list_or_read("sub/data.txt")
    assert (refused.value.status, refused.value.code) == (404, "not_found")


@windows_only
@pytest.mark.parametrize("operation", ["stat", "link", "list", "read"])
def test_nothing_is_reached_through_a_junction(tmp_path: Path, operation: str) -> None:
    reader = WorkspaceReader(_junction_workspace(tmp_path))
    calls = {
        "stat": lambda: reader.stat_entry("j/outsidesecret.txt"),
        "link": lambda: reader.read_link_text("j/outsidesecret.txt"),
        "list": lambda: reader.list_directory("j", limit=10, after=None),
        "read": lambda: reader.read_file_bytes("j/outsidesecret.txt"),
    }

    with pytest.raises(WorkspaceReaderError) as refused:
        calls[operation]()
    assert refused.value.status == 400


@windows_only
def test_a_folder_chain_stops_at_a_junction(tmp_path: Path) -> None:
    root = _junction_workspace(tmp_path)
    (root / "a").mkdir()
    (root / "j").rename(root / "a" / "j")  # "a" holds only the junction

    page = WorkspaceReader(root).list_directory(
        "", limit=10, after=None, collapse_single_child_directories=True
    )

    assert {e["name"]: e.get("leaf_directory_path") for e in page.data}["a"] is None


def _drive_relative() -> str:
    """A name in the current directory of this drive, which is outside any workspace."""
    return f"{Path.cwd().drive}outside.txt"


@windows_only
@pytest.mark.parametrize("path", ["../outside.txt", "up/outside.txt", "UP/outside.txt"])
@pytest.mark.parametrize("operation", ["stat", "link"])
def test_stat_and_link_refuse_a_parent_outside_the_workspace(
    tmp_path: Path, path: str, operation: str
) -> None:
    """The cases the upstream stat and link refusal test checks, without its FIFO."""
    import _winapi

    root = _workspace(tmp_path)
    _winapi.CreateJunction(str(tmp_path), str(root / "up"))
    reader = WorkspaceReader(root)
    call = reader.stat_entry if operation == "stat" else reader.read_link_text

    with pytest.raises(WorkspaceReaderError) as refused:
        call(path)
    assert refused.value.status == 400


@windows_only
@pytest.mark.parametrize(
    "path",
    [_drive_relative(), Path.cwd().drive, "\\\\server\\share\\x", "\\x", "a/../C:x"],
    ids=["drive-relative", "drive", "unc", "rooted", "normalized-to-drive"],
)
@pytest.mark.parametrize("operation", ["stat", "link", "list"])
def test_drive_and_unc_paths_are_refused(tmp_path: Path, path: str, operation: str) -> None:
    reader = WorkspaceReader(_workspace(tmp_path))
    calls = {
        "stat": lambda: reader.stat_entry(path),
        "link": lambda: reader.read_link_text(path),
        "list": lambda: reader.list_directory(path, limit=10, after=None),
    }

    with pytest.raises(WorkspaceReaderError) as refused:
        calls[operation]()
    assert refused.value.status == 400


@windows_only
async def test_a_search_refuses_a_drive_relative_scope(tmp_path: Path) -> None:
    request = SearchFilesRequest(
        query="outside",
        mode=FILE_SEARCH_MODE_SUBSTRING,
        source=FILE_SEARCH_SOURCE_WORKING_TREE,
        path=_drive_relative(),
    )

    with pytest.raises(ConnectError) as refused:
        await search_files(_workspace(tmp_path), request)
    assert refused.value.code is Code.INVALID_ARGUMENT


@windows_only
def test_windows_list_skips_unreadable_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent import windows_reparse

    for name in ("a.txt", "b.txt", "c.txt", "d.txt", "e.txt"):
        (tmp_path / name).touch()
    reader = WorkspaceReader(tmp_path)
    original = windows_reparse.open_resolved

    def unreadable_open(path: Path, *args: int, **kwargs: bool) -> int:
        if path.parent == tmp_path and path.name in {"b.txt", "e.txt"}:
            raise PermissionError(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(windows_reparse, "open_resolved", unreadable_open)
    first = reader.list_directory("", limit=2, after=None)
    last = reader.list_directory("", limit=2, after=first.last_id)

    assert [entry["name"] for entry in first.data] == ["a.txt", "c.txt"]
    assert first.has_more is True
    assert [entry["name"] for entry in last.data] == ["d.txt"]
    assert last.has_more is False


@windows_only
def test_a_changed_file_on_a_refs_drive_is_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent import windows_reparse, windows_workspace_links
    from omnigent.host.workspace_git import working_copy

    (tmp_path / "file.txt").write_text("text")
    real_stat = windows_reparse.resolved_stat
    file_ids = iter([(5 << 64) | 7, (6 << 64) | 7])

    def refs_stat(path: Path, **options: Any) -> os.stat_result:
        found = real_stat(path, **options)
        return windows_workspace_links._replaced(found, mode=found.st_mode, inode=next(file_ids))

    monkeypatch.setattr(windows_reparse, "resolved_stat", refs_stat)
    first = working_copy.working_metadata(tmp_path, "file.txt")
    second = working_copy.working_metadata(tmp_path, "file.txt")

    assert first is not None and second is not None
    assert first.size == 4 and first.modified_unix_nanos == second.modified_unix_nanos
    assert first.inode != second.inode
