"""Fork-specific gateway discovery behavior."""

import pytest

from omnigent.gateway_discovery import discover_models
from omnigent.gateway_models import WireApi
from tests.test_gateway_discovery import POLICY, REPORTING, FakeGateway, _target


@pytest.mark.parametrize(
    ("model_id", "provider", "endpoints", "expected"),
    [
        ("azure:claude-haiku-5", "azure", None, "responses"),
        ("claude-haiku-5", "azure", [], "responses"),
        ("azure:claude-haiku-5", "azure", ["/v1/chat/completions"], "chat"),
        ("azure:claude-haiku-5", "azure", ["/v1/responses"], "responses"),
        ("azure:claude-haiku-5", "azure", ["/chat/completions", "/responses"], "chat"),
        ("github-copilot:claude-haiku-5", "github-copilot", None, "chat"),
        ("azure:gemini-4-argon", "azure", None, "chat"),
    ],
)
def test_archestra_wire_api_uses_azure_catalog_provider(
    model_id: str, provider: str, endpoints: list[str] | None, expected: WireApi
) -> None:
    capabilities = {} if endpoints is None else {"supportedEndpoints": endpoints}
    gateway = FakeGateway(
        {
            "/v1/model-router/models": (200, {"data": [{"id": model_id}]}),
            "/api/llm-models/available": (
                200,
                [
                    {
                        "id": model_id.rsplit(":", 1)[-1],
                        "provider": provider,
                        "capabilities": capabilities,
                    }
                ],
            ),
        }
    )
    found = discover_models(
        _target("archestra", "/v1/model-router", reporting=REPORTING),
        policy=POLICY,
        transport=gateway.transport,
    )
    (model,) = found.models
    assert model.id == model_id
    assert model.wire_api == expected


@pytest.mark.parametrize("restricted", [True, False])
async def test_project_catalog_reaches_runner(db_uri: str, restricted: bool) -> None:
    from dataclasses import replace

    import httpx

    from omnigent.gateway_discovery import gateway_policy_from_config
    from omnigent.project_connection_models import managed_model_ids
    from tests.server.test_managed_connection_broker import H1, World, _binding
    from tests.test_managed_connection_auto_models import KEY, ORIGIN, _Gateway

    world = World(db_uri)
    service = world.service
    gateway = _Gateway()
    service.gateway_transport = httpx.MockTransport(gateway)
    service.gateway_policy = gateway_policy_from_config(
        {"managed_connections": {"allowed_gateway_origins": [ORIGIN]}}
    )
    owner = "owner"
    body = {
        "name": "Team",
        "gateway_url": ORIGIN,
        "route": "/v1",
        "api_key": KEY,
        "models": [
            {
                "id": "claude-opus-5",
                "harnesses": ["claude"],
                "display_name": "Primary",
                "vision": False,
                "context_window": 4096,
            }
        ],
    }
    if not restricted:
        body["model_allowlists"] = []
    cid = service.create(body, user_id=owner, allow_shared=False).id
    connection = service.fill_auto_models(cid, user_id=owner)
    assert connection is not None
    expected = ["claude-opus-5"] if restricted else ["claude-opus-5", "claude-haiku-5"]
    view = connection.to_response()["effective_models"]
    assert [m["id"] for m in view["claude"]] == expected
    assert {m["id"] for m in view["codex"]} >= {"gpt-6-luna", "gpt-6-astra"}
    assert managed_model_ids(service, cid, user_id=owner, family="claude") == expected
    session = world.session(owner, H1, world.project(owner, _binding(cid)))
    payload = await world.ask(owner, cid, session)
    assert payload is not None
    rows = [m for m in payload["models"] if "claude" in m["harnesses"]]
    assert [m["id"] for m in rows] == expected
    assert rows[0]["display_name"] == "Primary" and not rows[0]["vision"]
    assert rows[0]["context_window"] == 4096
    assert gateway.calls == 1
    assert replace(connection, catalog_at=0).effective_models() == connection.models
    gateway.listed = {"data": [{"id": "claude-opus-5"}]}
    service.discover(cid, user_id=owner)
    assert managed_model_ids(service, cid, user_id=owner, family="claude") == ["claude-opus-5"]
