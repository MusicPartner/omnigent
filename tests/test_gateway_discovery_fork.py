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


def test_auto_discovery_keeps_saved_models_when_gateway_url_needs_repair(db_uri: str) -> None:
    from omnigent.gateway_discovery import gateway_policy_from_config
    from omnigent.managed_connections import STORE_PROVIDER, ManagedConnectionError
    from tests.server.test_managed_connection_broker import World

    service = World(db_uri).service
    origin = "http://gateway.example.com"
    service.gateway_policy = gateway_policy_from_config(
        {"managed_connections": {"allowed_gateway_origins": [origin]}}
    )
    models = [{"id": "saved-model", "harnesses": ["claude"]}]
    service._store.upsert(
        "owner",
        STORE_PROVIDER,
        account_id="legacy",
        secret={"api_key": "test-key"},
        metadata={"gateway_url": origin, "models": models},
    )

    connection = service.ensure_auto_models("legacy", user_id="owner")
    assert connection is not None
    assert connection.models == tuple(models)
    assert connection.auto_models["status"] == "failed"
    assert "Update the connection URL" in connection.auto_models["message"]
    with pytest.raises(ManagedConnectionError, match="Update the connection URL"):
        service.secrets("legacy", user_id="owner")


@pytest.mark.parametrize("restricted", [False, True])
async def test_project_catalog_reaches_runner(db_uri: str, restricted: bool) -> None:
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
    if restricted:
        body["model_allowlists"] = ["claude"]
    cid = service.create(body, user_id=owner, allow_shared=False).id
    connection = service.fill_auto_models(cid, user_id=owner)
    assert connection is not None
    expected = ["claude-opus-5"] if restricted else ["claude-haiku-5", "claude-opus-5"]
    view = connection.to_response()["effective_models"]
    assert [m["id"] for m in view["claude"]] == expected
    assert {m["id"] for m in view["codex"]} >= {"gpt-6-luna", "gpt-6-astra"}
    assert managed_model_ids(service, cid, user_id=owner, family="claude") == expected
    session = world.session(owner, H1, world.project(owner, _binding(cid)))
    payload = await world.ask(owner, cid, session)
    assert payload is not None
    rows = [m for m in payload["models"] if "claude" in m["harnesses"]]
    assert [m["id"] for m in rows] == expected
    opus = next(row for row in rows if row["id"] == "claude-opus-5")
    assert opus["display_name"] == "Primary" and not opus["vision"]
    assert opus["context_window"] == 4096
    assert gateway.calls == 1
    gateway.listed = {"data": [{"id": "claude-haiku-5"}]}
    service.discover(cid, user_id=owner)
    assert managed_model_ids(service, cid, user_id=owner, family="claude") == [
        "claude-opus-5" if restricted else "claude-haiku-5"
    ]


@pytest.mark.parametrize("family", ["claude", "codex"])
async def test_passthrough_uses_native_picker_and_runner_model(db_uri: str, family: str) -> None:
    from omnigent.project_connection_models import project_model_options
    from omnigent.runner.managed_connection_delivery import (
        DeliveredConnection,
        claude_model_for,
        codex_config_overrides,
    )
    from tests.server.routes.test_fork_connection_passthrough import _with_gateway
    from tests.server.test_managed_connection_broker import H1, World

    world = World(db_uri)
    _with_gateway(world.service, ["openai:gpt-6-luna", "anthropic:claude-haiku-5"])
    owner = "owner"
    cid = world.service.create(
        {
            "name": "Team",
            "gateway_url": "https://gateway.example.com",
            "backend": "archestra",
            "api_key": "inference-key",
            "passthrough_key": "passthrough-key",
            "passthrough_families": [family],
            "model_allowlists": [family],
            "models": [{"id": "saved-model", "harnesses": [family]}],
        },
        user_id=owner,
        allow_shared=False,
    ).id
    world.service.fill_auto_models(cid, user_id=owner)
    config = {"connections": {family: {"source": "managed", "connection_id": cid}}}
    native = [{"id": "native-model", "displayName": "Native model", "isDefault": True}]
    assert (
        project_model_options(
            native,
            project_config=config,
            family=family,
            managed_connections=world.service,
            user_id=owner,
        )
        == native
    )
    session = world.session(owner, H1, world.project(owner, config), family=family)
    payload = await world.ask(owner, cid, session)
    assert payload is not None
    assert payload["models"] == []
    delivered = DeliveredConnection(
        cid,
        payload["base_url"],
        payload["api_key"],
        tuple(payload["models"]),
        auth_mode=payload["auth_mode"],
        openai_base_url=payload["openai_base_url"],
    )
    assert delivered.subscription
    if family == "claude":
        assert claude_model_for(delivered, "native-model") == "native-model"
    else:
        assert 'model="native-model"' in codex_config_overrides(
            delivered, model_pick="native-model"
        )
