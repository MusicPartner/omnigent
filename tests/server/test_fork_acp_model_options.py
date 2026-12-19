"""Fork-owned tests: the ACP model-options route keeps the ``acp:<slug>`` agent key."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.testclient import TestClient

from omnigent.inner import acp_models
from omnigent.server import fork_acp_model_options
from omnigent.server.routes import _host_model_options, hosts
from omnigent.server.routes._sessions import helpers, orchestration


def _client(
    monkeypatch: pytest.MonkeyPatch,
    result: dict[str, Any] | BaseException,
    seen: list[str],
    *,
    owner_error: HTTPException | None = None,
) -> TestClient:
    async def owned_host(**_kwargs: Any) -> tuple[None, object]:
        if owner_error is not None:
            raise owner_error
        return None, SimpleNamespace(host_id="host-1")

    async def request(*, host_registry: Any, host_conn: Any, harness: str, timeout_s: float):
        seen.append(harness)
        timeouts.append(timeout_s)
        if isinstance(result, BaseException):
            raise result
        return result

    timeouts: list[float] = []
    monkeypatch.setattr(_host_model_options, "request_host_model_options", request)
    module = SimpleNamespace(
        _connected_owned_host=owned_host,
        _require_harness_setup_support=lambda _conn, _action: None,
        HostModelOptionsResponse=hosts.HostModelOptionsResponse,
    )
    router = APIRouter()
    fork_acp_model_options.add_acp_model_options_route(
        router, module, host_registry=None, host_store=None, auth_provider=None
    )
    app = FastAPI()
    app.include_router(router, prefix="/v1")
    client = TestClient(app)
    client.timeouts = timeouts  # type: ignore[attr-defined]
    return client


def test_route_forwards_the_full_acp_key(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    rows = [{"id": "auto", "model": "auto", "displayName": "Auto", "isDefault": True}]
    client = _client(
        monkeypatch, {"status": "ok", "models": rows, "routable_models": ["auto"]}, seen
    )

    response = client.get("/v1/hosts/host-1/acp-model-options/copilot-cli")

    assert response.status_code == 200
    assert seen == ["acp:copilot-cli"]
    assert response.json() == {"models": rows, "routable_models": ["auto"], "error": None}


@pytest.mark.parametrize("slug", ["Copilot", "a_b", "-x", "x" * 49])
def test_route_refuses_slugs_the_picker_never_seeds(
    monkeypatch: pytest.MonkeyPatch, slug: str
) -> None:
    seen: list[str] = []
    response = _client(monkeypatch, {"status": "ok"}, seen).get(
        f"/v1/hosts/h/acp-model-options/{slug}"
    )

    assert response.status_code == 400
    assert seen == []


def test_route_reports_a_host_failure_as_502(monkeypatch: pytest.MonkeyPatch) -> None:
    response = _client(monkeypatch, {"status": "failed", "error": "agent did not start"}, []).get(
        "/v1/hosts/h/acp-model-options/copilot-cli"
    )

    assert response.status_code == 502
    assert response.json()["detail"] == "agent did not start"


def test_route_waits_longer_than_the_host_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(monkeypatch, {"status": "ok", "models": []}, [])

    assert client.get("/v1/hosts/h/acp-model-options/copilot-cli").status_code == 200
    assert client.timeouts == [fork_acp_model_options.MODEL_OPTIONS_TIMEOUT_S]  # type: ignore[attr-defined]
    assert fork_acp_model_options.MODEL_OPTIONS_TIMEOUT_S > acp_models.LIST_MODELS_TIMEOUT_S


@pytest.mark.parametrize(
    ("error", "status"), [(TimeoutError(), 504), (ConnectionError("gone"), 502)]
)
def test_route_maps_host_transport_errors(
    monkeypatch: pytest.MonkeyPatch, error: BaseException, status: int
) -> None:
    response = _client(monkeypatch, error, []).get("/v1/hosts/h/acp-model-options/copilot-cli")

    assert response.status_code == status


@pytest.mark.parametrize("status", [403, 404])
def test_route_keeps_the_host_ownership_checks(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    seen: list[str] = []
    client = _client(
        monkeypatch, {"status": "ok"}, seen, owner_error=HTTPException(status_code=status)
    )

    assert client.get("/v1/hosts/other/acp-model-options/copilot-cli").status_code == status
    assert seen == []


def test_build_router_carries_the_route() -> None:
    router = fork_acp_model_options.build_router(
        hosts, host_registry=MagicMock(), host_store=MagicMock(), auth_provider=None
    )

    assert [getattr(route, "path", "") for route in router.routes] == [
        fork_acp_model_options.ROUTE
    ]


@pytest.mark.parametrize(
    "slug, expected", [("copilot-cli", "acp:copilot-cli"), ("example", "acp")]
)
def test_session_resolution_preserves_only_the_copilot_effort_family(slug, expected):
    conv = SimpleNamespace(agent_id="agent", harness_override=None, sub_agent_name=None)
    agent = SimpleNamespace(id="agent", bundle_location="bundle", operator_authored=True)
    spec = SimpleNamespace(executor=SimpleNamespace(config={"harness": f"acp:{slug}"}))
    cache = SimpleNamespace(load_spec=lambda *_args, **_kwargs: spec)
    assert helpers._resolve_harness_impl(conv, agent=agent, agent_cache=cache) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("curated", [False, True])
async def test_live_effort_updates_keep_the_picker_model_scope(monkeypatch, curated):
    from omnigent.server.schemas import NativeModelOption

    session_id = "session"
    pushed = {}
    rows = [
        {"id": model, "displayName": model, "isDefault": False} for model in ("first", "second")
    ]
    curated_rows = rows[:1] if curated else []
    monkeypatch.setattr(helpers, "_pushed_model_options_cache", pushed)
    monkeypatch.setattr(orchestration, "_pushed_model_options_cache", pushed)
    monkeypatch.setattr(orchestration, "_model_options_cache", {session_id: curated_rows})
    monkeypatch.setattr(helpers, "_resolve_harness", lambda _: "acp:copilot-cli")
    published = MagicMock()
    monkeypatch.setattr(helpers, "_publish_model_options", published)
    conv = SimpleNamespace(labels={})

    helpers._persist_external_model_options(
        session_id, conv, SimpleNamespace(data={"models": rows})
    )
    for index, value in enumerate(("high", "low")):
        reported = [dict(row) for row in rows]
        reported[index]["supportedReasoningEfforts"] = [{"reasoningEffort": value}]
        helpers._persist_external_model_options(
            session_id, conv, SimpleNamespace(data={"models": reported})
        )
        options = await orchestration._fetch_model_options(
            None, session_id, conv, harness="acp:copilot-cli"
        )
        assert [row["id"] for row in options] == [row["id"] for row in (curated_rows or rows)]
        assert {
            row.id: [option.reasoningEffort for option in row.supportedReasoningEfforts]
            for row in map(NativeModelOption.model_validate, options)
            if row.supportedReasoningEfforts
        } == ({rows[index]["id"]: [value]} if not curated or index == 0 else {})
    assert published.call_count == 3
