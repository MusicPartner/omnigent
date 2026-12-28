"""Fork tests: a host's ACP agents keep their names in the owner's harness catalog."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from omnigent._fork import acp_names
from omnigent.server.host_registry import HostConnection
from omnigent.server.routes.harnesses import create_harnesses_router
from tests.server.integration.test_fork_hosts_acp_agents import (  # noqa: F401
    _AGENT,
    _URL,
    _Mock,
    host,
)
from tests.server.integration.test_hosts_install_harness import (  # noqa: F401
    _HOST_ID,
    _enable_install_flag,
    install_app,
)

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.flaky(reruns=2, reruns_delay=1),
]

_BUILTIN = {**_AGENT, "id": "copilot-cli", "name": "GitHub Copilot", "editable": False}


@pytest.fixture(autouse=True)
def _forget_names() -> Iterator[None]:
    for held in (acp_names._names, acp_names._asked):
        held.clear()
    yield
    for held in (acp_names._names, acp_names._asked):
        held.clear()


@pytest.fixture()
def catalog(host: _Mock) -> _Mock:  # noqa: F811
    """The mock host's app, which also serves ``GET /v1/harnesses``."""
    host.app.state.host_store = host.host_store
    host.app.include_router(create_harnesses_router(), prefix="/v1")
    acp_names.use_registry(host.registry)
    return host


def _connection(mock: _Mock, *slugs: str) -> HostConnection:
    connection = mock.registry.get(_HOST_ID)
    assert connection is not None
    connection.hello.configured_harnesses = {f"acp:{slug}": True for slug in slugs}
    _ready(mock, *slugs)
    return connection


def _ready(mock: _Mock, *slugs: str) -> None:
    """Store the host's readiness, as its report does."""
    mock.host_store.update_harness_readiness(_HOST_ID, {f"acp:{slug}": True for slug in slugs})


async def _labels(mock: _Mock) -> dict[str, str]:
    async with AsyncClient(
        transport=ASGITransport(app=mock.app), base_url="http://test"
    ) as client:
        body = (await client.get("/v1/harnesses")).json()
    # Some rows only declare capabilities.
    return {row["id"]: row["label"] for row in body["data"] if "label" in row}


async def _answered() -> None:
    await asyncio.wait_for(asyncio.gather(*acp_names._requests), timeout=5)


async def test_the_catalog_names_an_agent_of_the_callers_host(catalog: _Mock) -> None:
    assert "acp:goose" not in await _labels(catalog)

    acp_names.learn(_connection(catalog, "goose"))
    await _answered()

    assert (await _labels(catalog))["acp:goose"] == "Goose"
    other = acp_names.catalog_rows(catalog.host_store, "other@example.com", set(), None)
    assert other == []


async def test_a_host_is_asked_once_for_the_agents_it_advertises(catalog: _Mock) -> None:
    connection = _connection(catalog, "goose")
    acp_names.learn(connection)
    acp_names.learn(connection)
    await _answered()
    acp_names.learn(connection)
    await _answered()
    assert [action for action, _ in catalog.asked] == ["list"]

    # Another agent appeared, as after ``omni setup``.
    acp_names.learn(_connection(catalog, "goose", "vibe"))
    await _answered()
    assert [action for action, _ in catalog.asked] == ["list", "list"]


async def test_an_old_host_is_not_asked(catalog: _Mock) -> None:
    connection = _connection(catalog, "goose")
    connection.hello.capabilities = []

    acp_names.learn(connection)
    await _answered()

    assert catalog.asked == []
    assert "acp:goose" not in await _labels(catalog)


async def test_a_change_in_the_form_names_the_agent_at_once(catalog: _Mock) -> None:
    async with AsyncClient(
        transport=ASGITransport(app=catalog.app), base_url="http://test"
    ) as client:
        await client.put(_URL, json={"name": "Goose", "command": "goose acp"})

    assert (await _labels(catalog))["acp:goose"] == "Goose"


async def test_an_agent_that_the_host_no_longer_has_is_not_listed(catalog: _Mock) -> None:
    acp_names.record(_HOST_ID, [_AGENT])
    _ready(catalog, "goose")
    assert (await _labels(catalog))["acp:goose"] == "Goose"

    # Deleted with ``omni setup``, which sends no list of names.
    _ready(catalog)

    assert "acp:goose" not in await _labels(catalog)


def test_a_built_in_is_left_to_the_web_and_a_listed_id_keeps_its_name() -> None:
    acp_names.record("h", [_BUILTIN, _AGENT])

    class _Store:
        def list_hosts(self, _user: str) -> list[Any]:
            fields = {"host_id": "h", "status": "online", "configured_harnesses": None}
            return [type("Host", (), fields)()]

    assert acp_names.catalog_rows(_Store(), None, set(), None) == [  # type: ignore[arg-type]
        {"id": "acp:goose", "label": "Goose"}
    ]
    assert acp_names.catalog_rows(_Store(), None, {"acp:goose"}, None) == []  # type: ignore[arg-type]
