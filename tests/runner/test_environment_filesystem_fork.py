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
