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
