"""Fork-owned tests for ``omnigent session create``, kept out of the upstream test file."""

from __future__ import annotations

import time
from types import SimpleNamespace

import click
import httpx
import pytest
import respx

from omnigent import server_rejection
from omnigent._fork.host_workspace_path import is_host_absolute_path
from omnigent.session_create_cli import MessageDenied, delete_session, queue_message
from tests.cli.test_session_create import _BASE, _SESSION, _FakeServer, _invoke
from tests.cli.test_session_create import server as server


def _client(status: int, body: dict) -> httpx.Client:
    return httpx.Client(
        base_url="http://server.example",
        transport=httpx.MockTransport(lambda request: httpx.Response(status, json=body)),
    )


def test_a_denied_message_names_the_servers_reason() -> None:
    client = _client(202, {"queued": False, "denied": True, "reason": "No secrets in prompts"})
    with pytest.raises(click.ClickException) as raised:
        queue_message(client, "conv_a", "hi")
    assert "a policy denied its message: No secrets in prompts" in raised.value.message


def test_a_denied_message_without_a_reason_still_reads_as_a_sentence() -> None:
    client = _client(202, {"queued": False, "denied": True})
    with pytest.raises(click.ClickException) as raised:
        queue_message(client, "conv_a", "hi")
    assert raised.value.message.endswith("a policy denied its message.")


def _delete_route(server: _FakeServer, status: int = 200) -> respx.Route:
    return server.router.delete(f"{_BASE}/v1/sessions/{_SESSION}").mock(
        return_value=httpx.Response(status, json={"id": _SESSION, "deleted": status == 200})
    )


def test_a_denied_first_message_deletes_the_new_session(server: _FakeServer) -> None:
    server.create()
    server.message(202, {"queued": False, "denied": True, "reason": "No secrets"})
    delete = _delete_route(server)

    result = _invoke(["--agent", "claude", "-m", "Go"])

    assert result.exit_code == 1
    assert delete.called
    assert result.stdout == ""
    assert (
        f"A policy denied the first message: No secrets. The new session {_SESSION} was deleted"
        in (result.stderr)
    )


def test_a_denied_first_message_still_names_the_session_when_it_cannot_be_deleted(
    server: _FakeServer,
) -> None:
    server.create()
    server.message(202, {"queued": False, "denied": True})
    _delete_route(server, status=403)

    result = _invoke(["--agent", "claude", "-m", "Go"])

    assert result.exit_code == 1
    assert result.stdout == f"{_SESSION}\n"
    assert "a policy denied its message" in result.stderr


def test_a_queued_first_message_deletes_nothing(server: _FakeServer) -> None:
    server.create()
    server.message()
    delete = _delete_route(server)

    result = _invoke(["--agent", "claude", "-m", "Go"])

    assert result.exit_code == 0
    assert result.stdout == f"{_SESSION}\n"
    assert not delete.called


def test_a_message_failure_other_than_denial_keeps_the_session(server: _FakeServer) -> None:
    server.create()
    server.message(409, {"error": {"message": "Session is archived"}})
    delete = _delete_route(server)

    result = _invoke(["--agent", "claude", "-m", "Go"])

    assert result.exit_code == 1
    assert result.stdout == f"{_SESSION}\n"
    assert not delete.called


def test_a_denial_carries_the_session_and_reason_for_cleanup() -> None:
    client = _client(202, {"queued": False, "denied": True, "reason": "No secrets"})
    with pytest.raises(MessageDenied) as raised:
        queue_message(client, "conv_a", "hi")
    assert (raised.value.session_id, raised.value.reason) == ("conv_a", "No secrets")
    assert raised.value.removed_message() == (
        "A policy denied the first message: No secrets. The new session conv_a was deleted."
    )


def test_a_queued_message_is_not_a_denial() -> None:
    queue_message(_client(202, {"queued": True}), "conv_a", "hi")


def test_a_denied_session_without_a_reason_has_a_plain_removed_message() -> None:
    assert MessageDenied("conv_a", None).removed_message() == (
        "A policy denied the first message. The new session conv_a was deleted."
    )


def test_delete_session_calls_the_delete_route_and_reports_success() -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        return httpx.Response(200, json={"id": "conv_a", "deleted": True})

    client = httpx.Client(base_url="http://server.example", transport=httpx.MockTransport(handler))
    assert delete_session(client, "conv_a") is True
    assert seen == [("DELETE", "/v1/sessions/conv_a")]


def test_delete_session_waits_out_a_rate_limit_then_deletes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(
        server_rejection, "time", SimpleNamespace(monotonic=time.monotonic, sleep=sleeps.append)
    )
    statuses = iter([429, 200])
    client = httpx.Client(
        base_url="http://server.example",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(next(statuses), json={"id": "conv_a", "deleted": True})
        ),
    )
    assert delete_session(client, "conv_a") is True
    assert len(sleeps) == 1


def test_delete_session_reports_a_refused_or_unreachable_delete() -> None:
    assert delete_session(_client(403, {"error": "forbidden"}), "conv_a") is False

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    client = httpx.Client(
        base_url="http://server.example", transport=httpx.MockTransport(unreachable)
    )
    assert delete_session(client, "conv_a") is False


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/srv/app", True),
        (r"D:\work", True),
        ("D:/work", True),
        (r"\\server\share\app", True),
        ("repo", False),
        (r"work\app", False),
        ("D:work", False),
        ("~/app", False),
    ],
)
def test_host_workspace_accepts_posix_drive_and_unc_paths(path: str, expected: bool) -> None:
    assert is_host_absolute_path(path) is expected


def test_session_create_sends_the_copilot_modes_it_was_given() -> None:
    from omnigent.session_create_cli import ScriptedSession, create_body

    spec = ScriptedSession(
        agent_id="agent_1",
        host_id="host_1",
        workspace=None,
        permission_mode="allow-all",
        execution_mode="plan",
    )
    body = create_body(spec)
    assert (body["permission_mode"], body["execution_mode"]) == ("allow-all", "plan")
    assert "execution_mode" not in create_body(ScriptedSession("agent_1", "host_1", None))
