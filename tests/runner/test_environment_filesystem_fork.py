"""Fork-owned environment filesystem tests."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import quote

import httpx
import pytest

from omnigent._fork import confined_fs
from omnigent.entities import DEFAULT_ENVIRONMENT_ID
from omnigent.entities.environment_filesystem import InvalidPath
from omnigent.inner.windows_os_delete import wrap_environment_delete
from omnigent.runner.environment_filesystem import CallerProcessFilesystem
from omnigent.runner.resource_registry import SessionResourceRegistry
from tests._helpers.windows_reparse_points import convert_to_junction, short_name
from tests.runner.test_environment_filesystem import (  # noqa: F401
    app,
    client,
    registry,
    workspace,
)


@pytest.mark.windows_only
@pytest.mark.asyncio
@pytest.mark.parametrize("stdout", ["", '{"matches": []}\n[stdout truncated]'])
async def test_content_search_rejects_invalid_helper_output_on_windows(
    registry: SessionResourceRegistry,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    stdout: str,
) -> None:
    """Windows runs the content-search helper by argv, and bad output is an error."""
    from omnigent.runner.content_search import search_content
    from omnigent.workspace_content_search import content_search_script

    environment = registry._primary_envs["conv_test"]
    launch = AsyncMock(return_value={"stdout": stdout})
    monkeypatch.setattr(environment, "launch_command", launch)
    assert await search_content(environment, "needle") == {
        "error": "Content search could not run in this workspace. Try again."
    }
    launch.assert_awaited_once()
    args, kwargs = launch.await_args
    command = args[0]
    assert command[:5] == [sys.executable, "-I", "-X", "utf8", "-c"]
    assert command[-1] == content_search_script("needle")
    assert kwargs == {"timeout": 20, "max_output": 4 * 1024 * 1024}


@pytest.mark.windows_only
@pytest.mark.asyncio
async def test_search_scopes_to_a_subdirectory_with_a_windows_base(
    client: httpx.AsyncClient,  # noqa: F811
) -> None:
    """A scoped search reports the native base path and paths relative to it."""
    scoped = await client.get(
        f"/v1/sessions/conv_test/resources/environments/{DEFAULT_ENVIRONMENT_ID}/search/src?q=."
    )
    assert scoped.status_code == 200, scoped.text
    body = scoped.json()
    base = Path(body["base"])
    assert base.name == "src"
    assert base.parent.name == "workspace"
    assert {e["path"] for e in body["data"]} == {"main.py"}


@pytest.mark.asyncio
async def test_content_search_does_not_follow_workspace_symlink(
    client: httpx.AsyncClient,  # noqa: F811
    workspace: Path,  # noqa: F811
) -> None:
    outside = workspace.parent / "outside-search.txt"
    outside.write_text("synthetic-outside-marker\n", encoding="utf-8")
    try:
        (workspace / "link.txt").symlink_to(outside)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink creation requires privilege or Developer Mode")
        raise
    response = await client.get(
        "/v1/sessions/conv_test/resources/environments/default/content-search",
        params={"q": "synthetic-outside-marker"},
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert "error" not in result, result
    assert result["matches"] == []


@pytest.mark.asyncio
async def test_read_text_byte_cap_truncates_on_utf8_boundary_with_explicit_encoding(
    workspace: Path,  # noqa: F811
) -> None:
    """Upstream's case, writing UTF-8 explicitly (the ANSI code page writes "é" as one byte)."""
    from omnigent.inner.datamodel import OSEnvSandboxSpec, OSEnvSpec
    from omnigent.inner.os_env import create_os_environment
    from omnigent.runner.environment_filesystem import CallerProcessFilesystem

    (workspace / "accents.txt").write_text("aé", encoding="utf-8")
    os_env = create_os_environment(
        OSEnvSpec(type="caller_process", cwd=str(workspace), sandbox=OSEnvSandboxSpec(type="none"))
    )
    assert os_env is not None

    content = await CallerProcessFilesystem(os_env).read("accents.txt", max_bytes=2)

    assert content.truncated is True
    assert content.data.decode("utf-8") == "a"


@pytest.mark.parametrize(
    ("path", "windows_root"),
    [
        ("/etc/hosts", "\\"),
        ("C:/repo/a.py", "C:\\"),
        # POSIX resolves the two slashes to one, so its root is no share.
        ("//server/share/a.txt", "\\\\server\\share\\"),
    ],
)
def test_an_unconfined_environment_reaches_the_paths_own_drive_or_share(
    path: str, windows_root: str
) -> None:
    root = confined_fs.unconfined_root(path)

    assert root.path == Path(windows_root if sys.platform == "win32" else "/")
    assert (root.access, root.origin, root.kind) == ("write", "unconfined", "tree")


@pytest.mark.windows_only
@pytest.mark.asyncio
async def test_a_full_windows_path_deletes_only_inside_the_workspace(
    client: httpx.AsyncClient,  # noqa: F811
    workspace: Path,  # noqa: F811
) -> None:
    """A drive path deletes like a relative one; nothing outside the workspace goes."""
    import _winapi

    outside = workspace.parent / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_bytes(b"keep")
    _winapi.CreateJunction(str(outside), str(workspace / "linked"))  # type: ignore[attr-defined]
    base = f"/v1/sessions/conv_test/resources/environments/{DEFAULT_ENVIRONMENT_ID}/filesystem/"

    async def delete(path: Path, query: str = "") -> tuple[int, str | None]:
        response = await client.delete(base + quote(path.as_posix(), safe="/") + query)
        return response.status_code, response.json().get("type")

    refused = [
        await delete(outside / "keep.txt"),
        await delete(workspace / "linked" / "keep.txt"),
        await delete(workspace / ".." / "outside", "?recursive=true"),
        await delete(workspace, "?recursive=true"),
    ]
    assert [status for status, _ in refused] == [400] * 4
    assert await delete(workspace / "hello.txt") == (200, "file")
    assert (await delete(workspace / "hello.txt"))[0] == 404
    assert (await delete(workspace / "src"))[0] == 409
    assert await delete(workspace / "src", "?recursive=true") == (200, "directory")
    assert await delete(workspace / "linked", "?recursive=true") == (200, "symlink")
    assert [entry.name for entry in workspace.iterdir()] == ["logo.png"]
    assert (outside / "keep.txt").read_bytes() == b"keep"


@pytest.mark.windows_only
@pytest.mark.asyncio
async def test_a_whole_drive_is_refused_before_any_delete() -> None:
    """Both ways to delete are stand-ins, so a broken check cannot remove a file here."""
    upstream, confined = AsyncMock(), AsyncMock()
    environment = SimpleNamespace(
        _absolute=lambda path: True,
        _root=Path("C:/work/app"),
        _delete_in_workspace=confined,
    )
    delete = wrap_environment_delete(upstream)

    for drive in ("C:/", "C:\\", "D:/"):
        with pytest.raises(InvalidPath):
            await delete(environment, drive, recursive=True)

    upstream.assert_not_awaited()
    confined.assert_not_awaited()


@pytest.mark.windows_only
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "spelling",
    ["src./main.py", "src/main.py.", "src/main.py ", "src/main.py::$DATA", "short", "device"],
)
async def test_another_spelling_of_a_full_windows_path_deletes_nothing(
    client: httpx.AsyncClient,  # noqa: F811
    workspace: Path,  # noqa: F811
    spelling: str,
) -> None:
    """Windows opens the file under each of these names; the delete takes only its own name."""
    stored = workspace / "src" / "main.py"
    path = f"{workspace.as_posix()}/{spelling}"
    if spelling == "device":
        path = f"//?/{stored.as_posix()}"
    elif spelling == "short":
        stored = workspace / "a long file name.txt"
        stored.write_bytes(b"keep")
        path = f"{workspace.as_posix()}/{short_name(stored)}"
        if Path(path).name == stored.name:
            pytest.skip("this volume makes no short names")
    base = f"/v1/sessions/conv_test/resources/environments/{DEFAULT_ENVIRONMENT_ID}/filesystem/"

    response = await client.delete(base + quote(path, safe=""))

    assert response.status_code == 400, response.text
    assert stored.exists()


@pytest.mark.windows_only
@pytest.mark.asyncio
async def test_a_parent_swapped_after_the_check_does_not_redirect_a_full_path_delete(
    client: httpx.AsyncClient,  # noqa: F811
    workspace: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The folder turns into a junction between the check of the full path and the delete."""
    outside = workspace.parent / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_bytes(b"keep")
    (workspace / "swapped").mkdir()
    delete = CallerProcessFilesystem._delete_in_workspace

    async def swap_then_delete(
        self: CallerProcessFilesystem, path: str, **options: bool
    ) -> object:
        convert_to_junction(workspace / "swapped", outside)
        return await delete(self, path, **options)

    monkeypatch.setattr(CallerProcessFilesystem, "_delete_in_workspace", swap_then_delete)
    path = quote((workspace / "swapped" / "keep.txt").as_posix(), safe="/")
    base = f"/v1/sessions/conv_test/resources/environments/{DEFAULT_ENVIRONMENT_ID}/filesystem/"

    response = await client.delete(base + path)

    assert response.status_code == 400, response.text
    assert (outside / "keep.txt").read_bytes() == b"keep"
