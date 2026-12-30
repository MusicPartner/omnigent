"""The name that native Copilot notes for its session reaches the web's session."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from omnigent._fork import copilot_native_status, copilot_native_title


async def test_copilots_name_is_offered_once_after_a_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, object]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"renamed": True})

    ended: list[str] = []

    async def original(_client: object, *, session_id: str, terminal: object) -> None:
        ended.append(session_id)

    followed = SimpleNamespace(log=(tmp_path / "events.jsonl", tmp_path))
    monkeypatch.setattr(copilot_native_status, "_sessions", {"conv_1": followed})
    post = copilot_native_title._name_after_a_turn(original, None)
    workspace = tmp_path / "workspace.yaml"
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), base_url="http://server.invalid"
    ) as client:
        # Not written yet, half written, without a name, named, unchanged, named anew.
        for text in (None, "name: [", "cwd: /work", "name: Fix it", "name: Fix it", "name: Tests"):
            if text is not None:
                workspace.write_text(text, encoding="utf-8")
            await post(client, session_id="conv_1", terminal=None)
        await post(client, session_id="conv_other", terminal=None)
    # The route that never replaces a name a person chose.
    route = "/v1/sessions/conv_1/auto-title"
    assert seen == [(route, {"title": "Fix it"}), (route, {"title": "Tests"})]
    assert ended == ["conv_1"] * 6 + ["conv_other"]
