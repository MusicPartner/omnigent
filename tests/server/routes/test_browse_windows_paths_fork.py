"""Windows drive and UNC paths reach the runner intact through the session filesystem route."""

from __future__ import annotations

import dataclasses

import httpx
import pytest

from omnigent._fork.windows_browse_path import (
    normalize_windows_browse_path,
    runner_segment_prefix,
)
from omnigent.runtime import set_runner_router
from tests.server.routes.test_session_resources import (  # noqa: F401
    _FAMILY_ENCLOSING_ID,
    _FAMILY_INHERITED_HOST_ID,
    _FAMILY_NESTED_WORKER_ID,
    _FAMILY_OTHER_HOST_ID,
    _FAMILY_OTHER_HOST_TWIN_ID,
    _FAMILY_ROOT_WORKSPACE_ID,
    _FAMILY_SAME_ROOT_ID,
    _FAMILY_WORKER_ID,
    _FakeRunnerClient,
    _FakeRunnerRouter,
    _FamilyConversationStore,
    _fs_delete_payload,
    _fs_list_payload,
    _sessions_app,
    app,
    client,
    runner_globals_reset,
)

_SESSION_FILESYSTEM = (
    "/v1/sessions/79b22ebd2309e48fdeb450c65611d51b/resources/environments/default/filesystem"
)


@pytest.mark.parametrize(
    ("client_path", "expected"),
    [
        ("C:/repo/a.py", "C:/repo/a.py"),
        ("c:\\repo\\a.py", "c:/repo/a.py"),
        ("\\\\server\\share\\a.txt", "//server/share/a.txt"),
        ("\\\\server/share/a.txt", "//server/share/a.txt"),
        ("//server/share/a.txt", "//server/share/a.txt"),
        ("Users/me/a.txt", None),
        ("/etc/hosts", None),
        ("/server/share/a.txt", None),
        ("//server", None),
        ("///x/y", None),
        ("C:", None),
    ],
)
def test_normalize_windows_browse_path(client_path: str, expected: str | None) -> None:
    assert normalize_windows_browse_path(client_path) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [("C:/a", ""), ("//server/share/a", "%2F%2F"), ("/etc/hosts", None), ("a/b", None)],
)
def test_runner_segment_prefix(path: str, expected: str | None) -> None:
    assert runner_segment_prefix(path) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url_path", "expected_segment"),
    [
        # UNC rides as encoded backslashes so no proxy can merge its leading slashes.
        ("/%5C%5Cserver/share/dir/a.txt", "/filesystem/%2F%2Fserver/share/dir/a.txt?"),
        ("/C%3A/repo/a.txt", "/filesystem/C%3A/repo/a.txt?"),
        # POSIX is unchanged: the leading slash comes back as one %2F.
        ("/Users/me/a.txt", "/filesystem/%2FUsers/me/a.txt?"),
    ],
)
async def test_base_host_forwards_windows_paths_to_the_runner(
    client: httpx.AsyncClient,  # noqa: F811
    url_path: str,
    expected_segment: str,
) -> None:
    fake_runner = _FakeRunnerClient(payload=_fs_list_payload())
    set_runner_router(_FakeRunnerRouter(fake_runner))  # type: ignore[arg-type]

    response = await client.get(f"{_SESSION_FILESYSTEM}{url_path}?base=host")

    assert response.status_code == 200, response.text
    assert expected_segment in fake_runner.calls[0][1]


_WORKER = r"C:\work\project-worktrees\worker"
_FAMILY = {"scope": "family", "base": "host"}


def _windows_family(source_workspace: str = r"C:\work\project\app") -> _FamilyConversationStore:
    """The upstream family with every workspace on a Windows drive instead of under ``/``."""
    store = _FamilyConversationStore(source_workspace=source_workspace)
    for member_id, workspace in (
        (_FAMILY_WORKER_ID, _WORKER),
        (_FAMILY_NESTED_WORKER_ID, "c:/work/project-worktrees/worker/nested/"),
        (_FAMILY_OTHER_HOST_TWIN_ID, _WORKER + r"\nested"),
        (_FAMILY_OTHER_HOST_ID, r"C:\work\remote"),
        (_FAMILY_ROOT_WORKSPACE_ID, "C:\\"),
        (_FAMILY_SAME_ROOT_ID, r"C:\work\project\app"),
        (_FAMILY_ENCLOSING_ID, r"C:\work\project"),
        (_FAMILY_INHERITED_HOST_ID, r"C:\work\project-worktrees\inherited"),
    ):
        store._conversations[member_id] = dataclasses.replace(
            store._conversations[member_id], workspace=workspace
        )
    return store


async def _read_family_image(
    path: str, store: _FamilyConversationStore
) -> tuple[httpx.Response, list[tuple[str, str]]]:
    fake_runner = _FakeRunnerClient(payload=_fs_list_payload())
    set_runner_router(_FakeRunnerRouter(fake_runner))  # type: ignore[arg-type]
    transport = httpx.ASGITransport(app=_sessions_app(store))
    async with httpx.AsyncClient(transport=transport, base_url="http://server") as http:
        response = await http.get(f"{_SESSION_FILESYSTEM}/{path}", params=_FAMILY)
    return response, fake_runner.calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "member_id", "member_path"),
    [
        ("C:/work/project-worktrees/worker/shots/Shot.png", _FAMILY_WORKER_ID, "shots/Shot.png"),
        # Windows ignores case in a path; the member's own spelling of the file is kept.
        ("c:/Work/project-worktrees/WORKER/Shot.png", _FAMILY_WORKER_ID, "Shot.png"),
        ("C:%5Cwork%5Cproject-worktrees%5Cworker%5Cshot.png", _FAMILY_WORKER_ID, "shot.png"),
        # The deepest workspace wins, also over the same path on another host.
        ("C:/work/project-worktrees/worker/nested/shot.png", _FAMILY_NESTED_WORKER_ID, "shot.png"),
        ("C:/work/project/notes/shot.png", _FAMILY_ENCLOSING_ID, "notes/shot.png"),
    ],
)
async def test_family_scope_reads_a_windows_workers_workspace(
    runner_globals_reset: None,  # noqa: F811
    path: str,
    member_id: str,
    member_path: str,
) -> None:
    response, calls = await _read_family_image(path, _windows_family())

    assert response.status_code == 200, response.text
    assert response.headers["X-Omnigent-File-Scope"] == "family"
    [(_method, url)] = calls
    assert url.startswith(
        f"/v1/sessions/{member_id}/resources/environments/default/filesystem/{member_path}?"
    )
    assert "scope=workspace" in url


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "status"),
    [
        # The displayed session's own workspace, in any case.
        ("C:/work/project/app/shot.png", 404),
        ("c:/WORK/project/app/shot.png", 404),
        # Held only by the drive root, which never matches.
        ("C:/elsewhere/shot.png", 404),
        # Another drive, a name that only starts like the workspace, and the workspace itself.
        ("D:/work/project-worktrees/worker/shot.png", 404),
        ("C:/work/project-worktrees/worker-2/shot.png", 404),
        ("C:/work/project-worktrees", 404),
        # Held only by a member on another host.
        ("C:/work/remote/shot.png", 404),
        # A drive-less spelling is another path.
        ("work/project-worktrees/worker/shot.png", 404),
        ("C:work/project-worktrees/worker/shot.png", 404),
        # Not canonical, with either separator.
        ("C:/work/project-worktrees/worker/%2E%2E/other/shot.png", 400),
        ("C:/work/project-worktrees/worker%5C..%5Cother%5Cshot.png", 400),
        ("C:/work/project-worktrees/worker//shot.png", 400),
        ("%5C%5Cserver/share/shot.png", 400),
    ],
)
async def test_family_scope_refuses_windows_paths_outside_every_workspace(
    runner_globals_reset: None,  # noqa: F811
    path: str,
    status: int,
) -> None:
    response, calls = await _read_family_image(path, _windows_family())

    assert response.status_code == status, response.text
    assert calls == []
    assert "X-Omnigent-File-Scope" not in response.headers


@pytest.mark.asyncio
async def test_family_scope_fails_closed_for_a_session_on_a_whole_drive(
    runner_globals_reset: None,  # noqa: F811
) -> None:
    path = "C:/work/project-worktrees/worker/shot.png"
    response, calls = await _read_family_image(path, _windows_family("C:\\"))

    assert response.status_code == 404, response.text
    assert calls == []


@pytest.mark.parametrize(
    ("root", "path", "inside"),
    [
        # A POSIX path is compared exactly, as before.
        ("/work/app", "/work/app/a.png", True),
        ("/work/app", "/Work/app/a.png", False),
        ("/work/app", "/work/app", False),
        ("C:/work/app", "c:/WORK/App/a.png", True),
        ("C:/work/app", "/work/app/a.png", False),
    ],
)
def test_workspace_holds(root: str, path: str, inside: bool) -> None:
    from omnigent._fork.windows_browse_path import workspace_holds

    assert workspace_holds(root, path) is inside


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("workspace", "query", "sent"),
    [
        (r"C:\work\project\app", "", ""),
        (r"C:\work\project\app", "?recursive=false", ""),
        (r"C:\work\project\app", "?recursive=true", "?recursive=true"),
        (r"\\server\share\app", "?recursive=true", "?recursive=true"),
        ("/work/project/app", "?recursive=true", ""),
        (None, "?recursive=true", ""),
    ],
)
async def test_a_folder_delete_hands_recursive_only_to_a_windows_runner(
    runner_globals_reset: None,  # noqa: F811
    workspace: str | None,
    query: str,
    sent: str,
) -> None:
    """The runner's advice "use recursive=true" works on Windows; elsewhere nothing changes."""
    store = _FamilyConversationStore(source_workspace=workspace)  # type: ignore[arg-type]
    fake_runner = _FakeRunnerClient(payload=_fs_delete_payload())
    set_runner_router(_FakeRunnerRouter(fake_runner))  # type: ignore[arg-type]
    transport = httpx.ASGITransport(app=_sessions_app(store))

    async with httpx.AsyncClient(transport=transport, base_url="http://server") as http:
        response = await http.delete(f"{_SESSION_FILESYSTEM}/old{query}")

    assert response.status_code == 200, response.text
    assert fake_runner.calls == [("DELETE", f"{_SESSION_FILESYSTEM}/old{sent}")]
