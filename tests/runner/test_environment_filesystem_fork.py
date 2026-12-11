"""Fork-owned environment filesystem tests."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from tests.runner.test_environment_filesystem import (  # noqa: F401
    app,
    client,
    registry,
    workspace,
)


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
