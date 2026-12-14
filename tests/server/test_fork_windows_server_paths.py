"""Server paths and bundle edits that must not depend on the server's OS separators or modes."""

from __future__ import annotations

import io
import tarfile
from pathlib import Path

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Mount

from omnigent.server.agent_config import edit_agent_bundle
from omnigent.server.app import _SPAStaticFiles
from omnigent.server.schemas import AgentConfigPatch
from tests._helpers.session import bundle_files

_CONFIG = b"spec_version: 1\nname: example\nexecutor:\n  config:\n    harness: claude-sdk\n"
_SECRET = "outside the web ui"


@pytest.fixture
async def web_ui(tmp_path: Path):
    dist = tmp_path / "web-ui"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id='root'></div>", encoding="utf-8")
    (dist / "assets" / "index-AbCd1234.js").write_text("console.log(1);", encoding="utf-8")
    (tmp_path / "secret.txt").write_text(_SECRET, encoding="utf-8")
    app = Starlette(routes=[Mount("/", _SPAStaticFiles(directory=dist, html=True))])
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


async def test_an_unknown_api_route_is_a_json_404_not_the_spa_shell(
    web_ui: httpx.AsyncClient,
) -> None:
    for response in (await web_ui.get("/v1/nope"), await web_ui.get("/v1/sessions/x/y")):
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"
    shell = await web_ui.get("/c/conv_abc123")
    assert shell.status_code == 200
    assert "id='root'" in shell.text


async def test_hashed_assets_keep_their_immutable_cache(web_ui: httpx.AsyncClient) -> None:
    response = await web_ui.get("/assets/index-AbCd1234.js")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"


@pytest.mark.parametrize(
    "path",
    [
        "/..%5Csecret.txt",
        "/assets/..%5C..%5Csecret.txt",
        "/%2E%2E/secret.txt",
        "/ASSETS/..%5C..%5CSECRET.TXT",
    ],
)
async def test_a_separator_or_dot_dot_never_reaches_outside_the_web_ui(
    web_ui: httpx.AsyncClient, path: str
) -> None:
    response = await web_ui.get(path)
    assert _SECRET not in response.text
    assert response.status_code in {200, 404}


def test_a_bundle_edit_keeps_executable_scripts_and_exact_instruction_bytes() -> None:
    initial = bundle_files({"config.yaml": _CONFIG, "scripts/run.sh": b"#!/bin/sh\nexit 0\n"})
    buf = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(initial)) as source,
        tarfile.open(fileobj=buf, mode="w:gz") as archive,
    ):
        for member in source:
            if member.name.endswith("run.sh"):
                member.mode = 0o755
            archive.addfile(member, source.extractfile(member))

    bundle, spec = edit_agent_bundle(
        buf.getvalue(), AgentConfigPatch(instructions="line one\nline two\n")
    )

    assert spec.instructions == "line one\nline two\n"
    with tarfile.open(fileobj=io.BytesIO(bundle)) as archive:
        assert archive.getmember("./scripts/run.sh").mode & 0o111 == 0o111
        instructions = next(m for m in archive if m.name.startswith("./instructions-"))
        assert instructions.mode & 0o111 == 0
        extracted = archive.extractfile(instructions)
        assert extracted is not None
        assert extracted.read() == b"line one\nline two\n"
    # Saving the same text again is a no-op, not an "asset occupies the path" refusal.
    again, _ = edit_agent_bundle(bundle, AgentConfigPatch(instructions="line one\nline two\n"))
    assert again == bundle
