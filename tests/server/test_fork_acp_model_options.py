"""Fork-owned tests: the ACP model-options route keeps the ``acp:<slug>`` agent key."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from omnigent.server import fork_acp_model_options
from omnigent.server.routes import hosts


def _client(result: dict[str, Any], seen: list[str]) -> TestClient:
    async def owned_host(**_kwargs: Any) -> tuple[None, object]:
        return None, object()

    async def proxy(*, host_registry: Any, host_conn: Any, harness: str) -> dict[str, Any]:
        seen.append(harness)
        return result

    module = SimpleNamespace(
        _connected_owned_host=owned_host,
        _require_harness_setup_support=lambda _conn, _action: None,
        _proxy_model_options=proxy,
        HostModelOptionsResponse=hosts.HostModelOptionsResponse,
    )
    router = APIRouter()
    fork_acp_model_options.add_acp_model_options_route(
        router, module, host_registry=None, host_store=None, auth_provider=None
    )
    app = FastAPI()
    app.include_router(router, prefix="/v1")
    return TestClient(app)


def test_route_forwards_the_full_acp_key() -> None:
    seen: list[str] = []
    rows = [{"id": "auto", "model": "auto", "displayName": "Auto", "isDefault": True}]
    client = _client({"status": "ok", "models": rows, "routable_models": ["auto"]}, seen)

    response = client.get("/v1/hosts/host-1/acp-model-options/copilot-cli")

    assert response.status_code == 200
    assert seen == ["acp:copilot-cli"]
    assert response.json() == {"models": rows, "routable_models": ["auto"], "error": None}


@pytest.mark.parametrize("slug", ["Copilot", "a_b", "-x", "x" * 49])
def test_route_refuses_slugs_the_picker_never_seeds(slug: str) -> None:
    seen: list[str] = []
    response = _client({"status": "ok"}, seen).get(f"/v1/hosts/h/acp-model-options/{slug}")

    assert response.status_code == 400
    assert seen == []


def test_route_reports_a_host_failure_as_502() -> None:
    response = _client({"status": "failed", "error": "agent did not start"}, []).get(
        "/v1/hosts/h/acp-model-options/copilot-cli"
    )

    assert response.status_code == 502
    assert response.json()["detail"] == "agent did not start"


def test_hosts_router_carries_the_route() -> None:
    import omnigent.cli  # noqa: F401  (installs the fork patches)

    router = hosts.create_hosts_router(MagicMock(), MagicMock(), MagicMock())

    assert fork_acp_model_options.ROUTE in {getattr(route, "path", "") for route in router.routes}
