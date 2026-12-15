"""Sending a file to a terminal on a Windows host: the server passes on a drive path."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from omnigent.runtime import set_runner_router
from omnigent.terminals.file_names import TERMINAL_FILE_MAX_BYTES
from tests.server.routes.test_session_resources import (
    runner_globals_reset,  # noqa: F401 - a fixture
)
from tests.server.routes.test_terminal_files_route import (
    _app,
    _post,
    _Router,
    data_dir,  # noqa: F401 - a fixture
)

_STAGED = r"C:\Users\dev\.omnigent\omnigent-terminal-files\omnigent-terminal-ab12cd\0f\shot.png"


@pytest.mark.asyncio
async def test_answers_the_drive_path_a_windows_runner_staged(
    runner_globals_reset: None,  # noqa: F811
    data_dir: Path,  # noqa: F811
) -> None:
    del runner_globals_reset, data_dir

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"max_bytes": TERMINAL_FILE_MAX_BYTES})
        return httpx.Response(200, json={"path": _STAGED})

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond), base_url="http://runner")
    set_runner_router(_Router(client))  # type: ignore[arg-type]
    try:
        resp = await _post(_app())
    finally:
        await client.aclose()

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"path": _STAGED}
