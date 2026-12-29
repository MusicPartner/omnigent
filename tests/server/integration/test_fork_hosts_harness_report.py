"""Fork tests: the harness version report and update routes.

The mock host here answers the report and update frames; the app and the hello
handshake come from ``test_hosts_install_harness.py``.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Any

import pytest
from asgiref.testing import ApplicationCommunicator
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from omnigent.host.frames import (
    CAP_HARNESS_REPORT,
    HostHarnessReportFrame,
    HostHarnessReportResultFrame,
    HostUpdateHarnessFrame,
    HostUpdateHarnessResultFrame,
    decode_host_frame,
    encode_host_frame,
)
from omnigent.server.feature_flags import FeatureFlags
from omnigent.server.host_registry import HostRegistry
from omnigent.server.routes.hosts import create_hosts_router
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.host_store import HostStore
from tests.server.integration.test_hosts_install_harness import (  # noqa: F401
    _HOST_ID,
    _connect_mock_host,
    _enable_install_flag,
    install_app,
)

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.flaky(reruns=2, reruns_delay=1),
]


def _result_frame(frame: Any, replies: dict[str, Any]) -> Any:
    """The mock host's answer to one report or update frame, or ``None``."""
    if isinstance(frame, HostHarnessReportFrame):
        replies.setdefault("__report_calls__", []).append(frame.check_latest)
        reply = replies.get("__report__", {"status": "ok", "harnesses": []})
        return HostHarnessReportResultFrame(
            request_id=frame.request_id,
            status=reply.get("status", "ok"),
            harnesses=reply.get("harnesses", []),
            error=reply.get("error"),
        )
    if isinstance(frame, HostUpdateHarnessFrame):
        reply = replies.get(
            "__update__",
            {"status": "ok", "version_before": "0.1.0", "version_after": "0.2.0"},
        )
        replies.setdefault("__update_calls__", []).append((frame.harness, frame.force))
        return HostUpdateHarnessResultFrame(
            request_id=frame.request_id,
            status=reply.get("status", "ok"),
            version_before=reply.get("version_before"),
            version_after=reply.get("version_after"),
            running_sessions=reply.get("running_sessions"),
            error=reply.get("error"),
        )
    return None


@pytest.fixture()
async def install_setup(
    install_app: tuple[FastAPI, HostRegistry, HostStore, SqlAlchemyConversationStore],  # noqa: F811
) -> AsyncIterator[
    tuple[
        FastAPI,
        HostRegistry,
        ApplicationCommunicator,
        dict[str, Any],
        asyncio.Task[None],
    ]
]:
    """A connected mock host that advertises the report capability and answers its frames."""
    app, registry, _hs, _cs = install_app
    comm = await _connect_mock_host(app, registry)
    conn = registry.get(_HOST_ID)
    assert conn is not None
    conn.hello.capabilities = [*conn.hello.capabilities, CAP_HARNESS_REPORT]
    replies: dict[str, Any] = {}

    async def _drain() -> None:
        while True:
            output = await comm.receive_output(timeout=None)
            text = output.get("text")
            if output.get("type") != "websocket.send" or not isinstance(text, str):
                continue
            result = _result_frame(decode_host_frame(text), replies)
            if result is not None:
                await comm.send_input(
                    {"type": "websocket.receive", "text": encode_host_frame(result)}
                )

    drain_task = asyncio.create_task(_drain())
    try:
        yield app, registry, comm, replies, drain_task
    finally:
        drain_task.cancel()
        try:
            with suppress(asyncio.CancelledError):
                await drain_task
        finally:
            await comm.send_input({"type": "websocket.disconnect", "code": 1000})
            await comm.wait(timeout=5.0)


_REPORT_ROW = {
    "harness": "claude",
    "display": "Claude",
    "installed_version": "2.1.160",
    "minimum_version": "2.1.161",
    "latest_version": None,
    "latest_source": None,
    "latest_error": None,
    "status": "too-old",
    "can_update": True,
}


async def test_harness_report_returns_the_hosts_rows(
    install_setup: tuple[
        FastAPI,
        HostRegistry,
        ApplicationCommunicator,
        dict[str, dict[str, Any]],
        asyncio.Task[None],
    ],
) -> None:
    app, _registry, _comm, replies, _drain = install_setup
    replies["__report__"] = {"status": "ok", "harnesses": [_REPORT_ROW]}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(f"/v1/hosts/{_HOST_ID}/harnesses/report")

    assert resp.status_code == 200
    assert resp.json() == {
        "object": "harness_report",
        "host_id": _HOST_ID,
        "harnesses": [_REPORT_ROW],
    }
    assert replies["__report_calls__"] == [False]


async def test_harness_report_forwards_the_latest_check_only_when_asked(
    install_setup: tuple[
        FastAPI,
        HostRegistry,
        ApplicationCommunicator,
        dict[str, dict[str, Any]],
        asyncio.Task[None],
    ],
) -> None:
    app, _registry, _comm, replies, _drain = install_setup

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.get(f"/v1/hosts/{_HOST_ID}/harnesses/report")
        resp = await client.get(f"/v1/hosts/{_HOST_ID}/harnesses/report?check_latest=true")

    assert resp.status_code == 200
    assert replies["__report_calls__"] == [False, True]


async def test_harness_update_refuses_busy_host_until_forced(
    install_setup: tuple[
        FastAPI,
        HostRegistry,
        ApplicationCommunicator,
        dict[str, dict[str, Any]],
        asyncio.Task[None],
    ],
) -> None:
    app, _registry, _comm, replies, _drain = install_setup
    replies["__update__"] = {"status": "busy", "running_sessions": 2}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        busy = await client.post(f"/v1/hosts/{_HOST_ID}/harnesses/claude/update", json={})
        replies["__update__"] = {
            "status": "ok",
            "version_before": "2.1.160",
            "version_after": "2.1.170",
        }
        forced = await client.post(
            f"/v1/hosts/{_HOST_ID}/harnesses/claude/update", json={"force": True}
        )

    assert busy.status_code == 409
    assert busy.json()["code"] == "sessions_running"
    assert busy.json()["running_sessions"] == 2
    assert forced.status_code == 200
    assert forced.json()["status"] == "ok"
    assert forced.json()["version_after"] == "2.1.170"
    assert replies["__update_calls__"] == [("claude", False), ("claude", True)]


async def test_harness_update_failure_is_a_502_with_the_host_reason(
    install_setup: tuple[
        FastAPI,
        HostRegistry,
        ApplicationCommunicator,
        dict[str, dict[str, Any]],
        asyncio.Task[None],
    ],
) -> None:
    app, _registry, _comm, replies, _drain = install_setup
    replies["__update__"] = {
        "status": "failed",
        "error": "installer completed but 'claude' is still 2.1.160",
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(f"/v1/hosts/{_HOST_ID}/harnesses/claude/update", json={})

    assert resp.status_code == 502
    assert "still 2.1.160" in resp.json()["detail"]


async def test_harness_update_maps_a_host_refusal_to_a_400(
    install_setup: tuple[
        FastAPI,
        HostRegistry,
        ApplicationCommunicator,
        dict[str, dict[str, Any]],
        asyncio.Task[None],
    ],
) -> None:
    # The host, not the server, decides which harnesses it can update.
    app, _registry, _comm, replies, _drain = install_setup
    replies["__update__"] = {"status": "unsupported", "error": "cannot be updated from the UI"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(f"/v1/hosts/{_HOST_ID}/harnesses/cursor/update", json={})

    assert resp.status_code == 400
    assert replies["__update_calls__"] == [("cursor", False)]


async def test_harness_update_is_refused_while_an_install_of_the_family_runs(
    install_setup: tuple[
        FastAPI,
        HostRegistry,
        ApplicationCommunicator,
        dict[str, dict[str, Any]],
        asyncio.Task[None],
    ],
) -> None:
    app, registry, _comm, replies, _drain = install_setup
    conn = registry.get(_HOST_ID)
    assert conn is not None
    running = asyncio.create_task(asyncio.sleep(60))
    conn.inflight_installs["anthropic"] = running
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(f"/v1/hosts/{_HOST_ID}/harnesses/claude/update", json={})
    finally:
        running.cancel()
        conn.inflight_installs.pop("anthropic", None)

    assert resp.status_code == 409
    assert "__update_calls__" not in replies


async def test_harness_install_is_refused_while_an_update_of_the_family_runs(
    install_setup: tuple[
        FastAPI,
        HostRegistry,
        ApplicationCommunicator,
        dict[str, dict[str, Any]],
        asyncio.Task[None],
    ],
) -> None:
    app, registry, _comm, _replies, _drain = install_setup
    conn = registry.get(_HOST_ID)
    assert conn is not None
    running = asyncio.create_task(asyncio.sleep(60), name="harness-update:anthropic")
    conn.inflight_installs["anthropic"] = running
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(f"/v1/hosts/{_HOST_ID}/harnesses/claude/install")
    finally:
        running.cancel()
        conn.inflight_installs.pop("anthropic", None)

    assert resp.status_code == 409


async def test_harness_report_and_update_reject_a_host_without_the_capability(
    install_setup: tuple[
        FastAPI,
        HostRegistry,
        ApplicationCommunicator,
        dict[str, dict[str, Any]],
        asyncio.Task[None],
    ],
) -> None:
    app, registry, _comm, replies, _drain = install_setup
    conn = registry.get(_HOST_ID)
    assert conn is not None
    conn.hello.capabilities = [
        capability for capability in conn.hello.capabilities if capability != CAP_HARNESS_REPORT
    ]

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        report = await client.get(f"/v1/hosts/{_HOST_ID}/harnesses/report")
        update = await client.post(f"/v1/hosts/{_HOST_ID}/harnesses/claude/update", json={})

    assert report.status_code == 409
    assert report.json()["code"] == "harness_report_unsupported"
    assert update.status_code == 409
    assert "__update_calls__" not in replies


async def test_without_the_flag_only_the_reasons_can_be_read(
    install_app: tuple[FastAPI, HostRegistry, HostStore, SqlAlchemyConversationStore],  # noqa: F811
    install_setup: tuple[
        FastAPI,
        HostRegistry,
        ApplicationCommunicator,
        dict[str, dict[str, Any]],
        asyncio.Task[None],
    ],
) -> None:
    _app, registry, host_store, conv_store = install_app
    install_setup[3]["__report__"] = {"status": "ok", "harnesses": [_REPORT_ROW]}
    off_app = FastAPI()
    off_app.include_router(
        create_hosts_router(
            registry,
            host_store,
            conv_store,
            feature_flags=FeatureFlags(),
        ),
        prefix="/v1",
    )
    async with AsyncClient(transport=ASGITransport(app=off_app), base_url="http://test") as client:
        report = await client.get(f"/v1/hosts/{_HOST_ID}/harnesses/report")
        latest = await client.get(f"/v1/hosts/{_HOST_ID}/harnesses/report?check_latest=true")
        update = await client.post(f"/v1/hosts/{_HOST_ID}/harnesses/claude/update", json={})

    assert (report.status_code, report.json()["harnesses"]) == (200, [_REPORT_ROW])
    assert (latest.status_code, update.status_code) == (404, 404)
