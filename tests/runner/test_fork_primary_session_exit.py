"""A runner drains once the server deletes its primary session (fork patch)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from omnigent.debug_logging import PRIMARY_SESSION_ID_ENV_VAR
from omnigent.runner import fork_primary_session_exit as exit_patch

_PRIMARY = "0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def _primary_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PRIMARY_SESSION_ID_ENV_VAR, _PRIMARY)


@pytest.mark.parametrize(
    ("method", "path", "status", "expected"),
    [
        ("DELETE", f"/v1/sessions/{_PRIMARY}", 200, True),
        ("DELETE", "/v1/sessions/01234567-89AB-CDEF-0123-456789ABCDEF/", 204, True),
        ("DELETE", "/v1/sessions/ffffffffffffffffffffffffffffffff", 200, False),
        ("DELETE", f"/v1/sessions/{_PRIMARY}/resources", 200, False),
        ("DELETE", f"/v1/sessions/{_PRIMARY}", 404, False),
        ("GET", f"/v1/sessions/{_PRIMARY}", 200, False),
    ],
)
def test_only_a_successful_delete_of_the_primary_session_counts(
    method: str, path: str, status: int, expected: bool
) -> None:
    assert exit_patch.is_primary_session_delete(method, path, status) is expected


async def _app(scope: dict[str, Any], receive: Any, send: Any) -> None:
    status = 404 if scope["path"].endswith("missing") else 200
    await send({"type": "http.response.start", "status": status, "headers": []})
    await send({"type": "http.response.body", "body": b"{}"})


def _serve(paths: list[str], wait: float) -> tuple[bool, list[int]]:
    """Run the wrapped tunnel over *paths* and report whether it asked to shut down."""
    statuses: list[int] = []

    async def serve_tunnel(app: Any, *, shutdown_event: asyncio.Event) -> bool:
        for path in paths:
            scope = {"type": "http", "method": "DELETE", "path": path}

            async def send(message: dict[str, Any]) -> None:
                if message["type"] == "http.response.start":
                    statuses.append(message["status"])

            await app(scope, None, send)
        try:
            await asyncio.wait_for(shutdown_event.wait(), timeout=wait)
        except TimeoutError:
            return False
        return True

    wrapped = exit_patch.wrap_serve_tunnel(serve_tunnel, grace_seconds=0.05)

    async def scenario() -> bool:
        return await wrapped(_app, shutdown_event=asyncio.Event())

    return asyncio.run(scenario()), statuses


def test_deleting_the_primary_session_drains_the_tunnel_after_the_grace() -> None:
    drained, statuses = _serve([f"/v1/sessions/{_PRIMARY}"], wait=2)
    assert drained
    assert statuses == [200]


def test_other_deletes_leave_the_runner_up() -> None:
    drained, _statuses = _serve(
        ["/v1/sessions/ffffffffffffffffffffffffffffffff", f"/v1/sessions/{_PRIMARY}/resources"],
        wait=0.3,
    )
    assert not drained


def test_a_runner_without_a_primary_session_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(PRIMARY_SESSION_ID_ENV_VAR)
    drained, _statuses = _serve([f"/v1/sessions/{_PRIMARY}"], wait=0.3)
    assert not drained


def _serve_requests(requests: list[tuple[str, str]], wait: float) -> bool:
    """Like :func:`_serve`, for ``(method, path)`` requests of any method."""

    async def serve_tunnel(app: Any, *, shutdown_event: asyncio.Event) -> bool:
        async def send(message: dict[str, Any]) -> None:
            del message

        for method, path in requests:
            await app({"type": "http", "method": method, "path": path}, None, send)
        try:
            await asyncio.wait_for(shutdown_event.wait(), timeout=wait)
        except TimeoutError:
            return False
        return True

    wrapped = exit_patch.wrap_serve_tunnel(serve_tunnel, grace_seconds=0.05)

    async def scenario() -> bool:
        return await wrapped(_app, shutdown_event=asyncio.Event())

    return asyncio.run(scenario())


_FORK = "0" * 31 + "f"


def test_a_runner_serving_a_fork_stays_up_after_the_primary_delete() -> None:
    """The primary's forks keep using its runner; the server stops it after the last delete."""
    assert not _serve_requests(
        [("POST", f"/v1/sessions/{_FORK}/events"), ("DELETE", f"/v1/sessions/{_PRIMARY}")],
        wait=0.3,
    )


def test_the_runner_drains_once_its_last_served_session_is_deleted() -> None:
    assert _serve_requests(
        [
            ("POST", f"/v1/sessions/{_FORK}/events"),
            ("DELETE", f"/v1/sessions/{_PRIMARY}"),
            ("DELETE", f"/v1/sessions/{_FORK}"),
        ],
        wait=2,
    )
