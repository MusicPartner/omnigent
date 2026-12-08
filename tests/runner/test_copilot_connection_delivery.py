"""The runner hands a routed Copilot session's harness its managed connection."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.inner.copilot_provider import KEY_ENV, provider_from_env
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
)
from omnigent.runner import copilot_connection
from omnigent.runner.managed_connection_delivery import DeliveredConnection

CID = "0123456789abcdef0123456789abcdef"
KEY = "sk-fixture-1234567890"
ROUTED = {PROJECT_CONNECTION_LABEL_KEY: "copilot+isolated", MANAGED_CONNECTION_LABEL_KEY: CID}
DELIVERED = DeliveredConnection(
    CID, "https://gateway.example.com/v1", KEY, ({"id": "gateway-model", "default": True},)
)
SERVER = {"RUNNER_SERVER_URL": "http://server.example.com"}


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    yield
    copilot_connection._routes.clear()


async def _fetch_ok(connection_id: str, **kwargs: Any) -> DeliveredConnection:
    assert connection_id == CID
    assert kwargs == {"session_id": "s1", "server_url": "http://server.example.com"}
    return DELIVERED


async def _fetch_refused(connection_id: str, **kwargs: Any) -> DeliveredConnection:
    raise ProjectConnectionError("The project's managed connection cannot be used: declined")


async def test_a_routed_session_gets_the_provider_handoff_on_every_spawn() -> None:
    copilot_connection.note_session_labels("s1", ROUTED)
    await copilot_connection.prepare_session("s1", fetch=_fetch_ok, environ=SERVER)
    for harness in ("copilot", "acp"):
        env = copilot_connection.harness_env("s1", harness)
        provider = provider_from_env(env)
        assert provider is not None and provider.model(None) == "gateway-model"
        assert env[KEY_ENV] == KEY
    # Another harness of the session never gets the key.
    assert copilot_connection.harness_env("s1", "claude-sdk") == {}


async def test_an_unfetched_key_refuses_the_spawn_with_the_reason() -> None:
    copilot_connection.note_session_labels("s1", ROUTED)
    await copilot_connection.prepare_session("s1", fetch=_fetch_refused, environ=SERVER)
    with pytest.raises(ProjectConnectionError, match="declined"):
        copilot_connection.harness_env("s1", "copilot")
    await copilot_connection.prepare_session("s1", fetch=_fetch_ok, environ={})
    with pytest.raises(ProjectConnectionError, match="no server URL"):
        copilot_connection.harness_env("s1", "copilot")


@pytest.mark.parametrize(
    "labels",
    [
        None,
        {},
        {PROJECT_CONNECTION_LABEL_KEY: "claude", MANAGED_CONNECTION_LABEL_KEY: CID},
        {PROJECT_CONNECTION_LABEL_KEY: "copilot"},
    ],
)
async def test_an_unrouted_session_is_unchanged(labels: dict[str, str] | None) -> None:
    copilot_connection.note_session_labels("s1", labels)

    async def never(*_a: object, **_k: object) -> DeliveredConnection:
        raise AssertionError("no fetch for an unrouted session")

    await copilot_connection.prepare_session("s1", fetch=never, environ=SERVER)
    assert copilot_connection.harness_env("s1", "copilot") == {}


async def test_the_spawn_env_wrapper_adds_the_handoff_and_forget_drops_it() -> None:
    copilot_connection.note_session_labels("s1", ROUTED)
    await copilot_connection.prepare_session("s1", fetch=_fetch_ok, environ=SERVER)
    build = copilot_connection.wrap_build_spawn_env(
        lambda spec, harness, **kwargs: {"HARNESS_COPILOT_MODEL": "x"}
    )
    assert KEY_ENV in build(None, "copilot", session_id="s1")
    assert KEY_ENV not in build(None, "copilot", session_id="other")
    copilot_connection.wrap_forget(lambda session_id: None)("s1")
    assert KEY_ENV not in build(None, "copilot", session_id="s1")


def test_the_envelope_wrapper_records_the_session_labels() -> None:
    envelope = SimpleNamespace(session_id="s1", snapshot=SimpleNamespace(labels=ROUTED))
    parse = copilot_connection.wrap_parse_envelope(lambda body: envelope)
    assert parse({}) is envelope
    assert copilot_connection._routes["s1"].connection_id == CID
    assert copilot_connection.wrap_parse_envelope(lambda body: None)({}) is None
