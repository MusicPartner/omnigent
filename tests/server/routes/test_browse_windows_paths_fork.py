"""Windows drive and UNC paths reach the runner intact through the session filesystem route."""

from __future__ import annotations

import httpx
import pytest

from omnigent._fork.windows_browse_path import (
    normalize_windows_browse_path,
    runner_segment_prefix,
)
from omnigent.runtime import set_runner_router
from tests.server.routes.test_session_resources import (  # noqa: F401
    _FakeRunnerClient,
    _FakeRunnerRouter,
    _fs_list_payload,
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
