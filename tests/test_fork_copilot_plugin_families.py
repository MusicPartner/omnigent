"""Plugin families on the host tunnel: an older server never asks for Copilot rows."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from omnigent.host.frames import (
    CAP_PLUGINS,
    HostPluginsFrame,
    HostPluginsResultFrame,
    decode_host_frame,
    encode_host_frame,
)
from omnigent.server.routes import plugins as route

HOST_ID = "0000000000000000000000000000beef"


def test_plugins_frame_without_families_decodes_to_none() -> None:
    frame = decode_host_frame(json.dumps({"kind": "host.plugins", "request_id": "abc"}))

    assert isinstance(frame, HostPluginsFrame)
    assert frame.families is None


def test_plugins_frame_round_trips_its_families_and_omits_an_unset_one() -> None:
    sent = json.loads(encode_host_frame(HostPluginsFrame("abc", ["copilot"])))
    unset = json.loads(encode_host_frame(HostPluginsFrame("abc")))

    assert sent["families"] == ["copilot"]
    assert "families" not in unset
    assert decode_host_frame(encode_host_frame(HostPluginsFrame("abc", ["claude"]))).families == [
        "claude"
    ]


@pytest.mark.parametrize(
    ("raw", "decoded"),
    [("claude", None), ([1, 2], None), (["copilot", 3], None), (["copilot"], ["copilot"])],
    ids=["not-a-list", "not-strings", "mixed", "strings"],
)
def test_malformed_families_decode_as_none(raw: object, decoded: list[str] | None) -> None:
    frame = decode_host_frame(
        json.dumps({"kind": "host.plugins", "request_id": "abc", "families": raw})
    )

    assert isinstance(frame, HostPluginsFrame)
    assert frame.families == decoded


def _route_app(answer_from_host) -> tuple[FastAPI, list[str]]:
    sent: list[str] = []
    conn = SimpleNamespace(hello=SimpleNamespace(capabilities=[CAP_PLUGINS]), pending_plugins={})

    def send_text(connection, text: str) -> None:
        sent.append(text)
        answer_from_host(connection, decode_host_frame(text))

    registry = SimpleNamespace(get=lambda host_id: conn, send_text=send_text)
    app = FastAPI()
    app.include_router(
        route.create_plugins_router(registry, SimpleNamespace(), auth_provider=None),
        prefix="/v1",
    )
    return app, sent


def _answer_with_no_plugins(connection, frame: HostPluginsFrame) -> None:
    future = connection.pending_plugins[frame.request_id]
    future.set_result(HostPluginsResultFrame(request_id=frame.request_id, status="ok", plugins=[]))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("", None),
        ("?families=copilot", ["copilot"]),
        ("?families=claude&families=copilot", ["claude", "copilot"]),
    ],
    ids=["default", "copilot", "both"],
)
async def test_route_forwards_the_requested_families_to_the_host(
    monkeypatch: pytest.MonkeyPatch, query: str, expected: list[str] | None
) -> None:
    monkeypatch.setattr(route, "resolve_host_owner", lambda **_: None)
    seen: list[HostPluginsFrame] = []

    def answer(connection, frame: HostPluginsFrame) -> None:
        seen.append(frame)
        _answer_with_no_plugins(connection, frame)

    app, _ = _route_app(answer)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(f"/v1/hosts/{HOST_ID}/plugins{query}")

    assert response.status_code == 200
    assert [frame.families for frame in seen] == [expected]


@pytest.mark.asyncio
async def test_route_rejects_an_unknown_family_without_asking_the_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(route, "resolve_host_owner", lambda **_: None)
    app, sent = _route_app(_answer_with_no_plugins)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(f"/v1/hosts/{HOST_ID}/plugins?families=pi")

    assert response.status_code == 422
    assert sent == []
