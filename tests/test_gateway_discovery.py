"""Gateway model discovery and model tests against a fake gateway, per backend."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from typing import Any

import httpx
import pytest

from omnigent.gateway_discovery import (
    DiscoveredModel,
    GatewayError,
    GatewayPolicy,
    GatewayTarget,
    discover_models,
    gateway_policy_from_config,
    pick_default,
    run_model_test,
)

KEY = "sk-inference-1234567890abcdef"
REPORTING = "arch-reporting-1234567890abcdef"
ORIGIN = "https://gateway.example.com"
POLICY = gateway_policy_from_config({"managed_connections": {"allowed_gateway_origins": [ORIGIN]}})

Route = Callable[[httpx.Request], httpx.Response]


class FakeGateway:
    """Answers by request path and records every request."""

    def __init__(self, routes: Mapping[str, Route | tuple[int, Any]]) -> None:
        self.routes = dict(routes)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        route = self.routes.get(request.url.path)
        if route is None:
            return httpx.Response(404, json={"error": "not found"})
        if callable(route):
            return route(request)
        status, body = route
        return httpx.Response(status, json=body)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]


def _target(backend: str, route: str = "", *, reporting: str | None = None) -> GatewayTarget:
    return GatewayTarget(ORIGIN, ORIGIN + route, backend, KEY, reporting)


def _by_id(models: tuple[DiscoveredModel, ...]) -> dict[str, DiscoveredModel]:
    return {m.id: m for m in models}


ROUTER_MODELS = {
    "data": [
        {"id": "openai:gpt-6-luna", "owned_by": "openai"},
        {"id": "openai:gpt-6-astra", "owned_by": "openai"},
        {"id": "github-copilot:claude-haiku-5", "owned_by": "github-copilot"},
        {"id": "github-copilot:gemini-4-argon", "owned_by": "github-copilot"},
        {"id": "openai:text-embedding-4"},
    ]
}
ARCHESTRA_CATALOG = [
    {
        "id": "claude-haiku-5",
        "provider": "github-copilot",
        "displayName": "Claude Haiku 5",
        "capabilities": {
            "supportsToolCalling": True,
            "inputModalities": ["text", "image"],
            "supportedEndpoints": ["/chat/completions", "/responses"],
            "contextLength": 200000,
        },
    },
    {"id": "gpt-6-luna", "provider": "openai", "displayName": "GPT-6 Luna", "capabilities": {}},
]


def test_archestra_lists_the_router_and_enriches_with_the_reporting_key() -> None:
    def catalog(request: httpx.Request) -> httpx.Response:
        # Archestra takes the platform key bare; the Bearer form is the retry.
        if request.headers["authorization"] != REPORTING:
            return httpx.Response(401)
        return httpx.Response(200, json=ARCHESTRA_CATALOG)

    gateway = FakeGateway(
        {"/v1/model-router/models": (200, ROUTER_MODELS), "/api/llm-models/available": catalog}
    )
    found = discover_models(
        _target("archestra", "/v1/model-router", reporting=REPORTING),
        policy=POLICY,
        transport=gateway.transport,
    )
    models = _by_id(found.models)
    assert "openai:text-embedding-4" not in models
    assert gateway.requests[0].headers["authorization"] == f"Bearer {KEY}"
    haiku = models["github-copilot:claude-haiku-5"]
    assert (haiku.display_name, haiku.tools, haiku.vision, haiku.context_window) == (
        "Claude Haiku 5",
        True,
        True,
        200000,
    )
    # Both endpoints declared: the family decides (Claude speaks Chat Completions).
    assert haiku.wire_api == "chat"
    # github-copilot:claude-* is not served over the Anthropic Messages API.
    assert haiku.harnesses == ("copilot",)
    assert models["openai:gpt-6-luna"].harnesses == ("codex", "copilot")
    assert models["github-copilot:gemini-4-argon"].harnesses == ("copilot",)
    assert found.warnings == ()


def test_archestra_retries_the_catalog_with_a_bearer_key() -> None:
    def catalog(request: httpx.Request) -> httpx.Response:
        ok = request.headers["authorization"] == f"Bearer {REPORTING}"
        return httpx.Response(200, json=ARCHESTRA_CATALOG) if ok else httpx.Response(403)

    gateway = FakeGateway(
        {"/v1/model-router/models": (200, ROUTER_MODELS), "/api/llm-models/available": catalog}
    )
    found = discover_models(
        _target("archestra", "/v1/model-router", reporting=REPORTING),
        policy=POLICY,
        transport=gateway.transport,
    )
    assert _by_id(found.models)["openai:gpt-6-luna"].display_name == "GPT-6 Luna"


def test_archestra_without_a_reporting_key_lists_ids_with_a_warning() -> None:
    gateway = FakeGateway({"/v1/model-router/models": (200, ROUTER_MODELS)})
    found = discover_models(
        _target("archestra", "/v1/model-router"), policy=POLICY, transport=gateway.transport
    )
    assert gateway.paths() == ["/v1/model-router/models"]
    assert len(found.models) == 4
    assert "reporting API key" in found.warnings[0]


LITELLM_GROUPS = {
    "data": [
        {
            "model_group": "team-coder",
            "mode": "chat",
            "providers": ["azure"],
            "supports_function_calling": True,
            "supports_vision": False,
            "supports_reasoning": True,
            "max_input_tokens": 272000,
        },
        {"model_group": "chatgpt-mini", "mode": "responses"},
        {"model_group": "claude-haiku-5", "mode": "chat", "providers": ["anthropic"]},
        {"model_group": "embedder", "mode": "embedding"},
    ]
}
LITELLM_INFO = {
    "data": [
        {
            "model_name": "team-coder",
            "litellm_params": {"model": "azure/gpt-6-astra"},
            "model_info": {"display_name": "Team coder", "supported_endpoints": None},
        },
        {"model_name": "claude-haiku-5", "litellm_params": {"model": "os.environ/MODEL"}},
    ]
}


def test_litellm_classifies_aliases_by_their_backing_model() -> None:
    gateway = FakeGateway(
        {"/model_group/info": (200, LITELLM_GROUPS), "/v1/model/info": (200, LITELLM_INFO)}
    )
    found = discover_models(_target("litellm", "/v1"), policy=POLICY, transport=gateway.transport)
    models = _by_id(found.models)
    coder = models["team-coder"]
    assert (coder.backing_model, coder.display_name, coder.vendor) == (
        "azure/gpt-6-astra",
        "Team coder",
        "openai",
    )
    # mode "chat" does not restrict an OpenAI model: Responses, so Codex can use it.
    assert coder.wire_api == "responses"
    assert coder.harnesses == ("codex", "copilot")
    assert (coder.tools, coder.reasoning, coder.context_window) == (True, True, 272000)
    assert models["chatgpt-mini"].wire_api == "responses"
    assert models["claude-haiku-5"].backing_model is None
    assert models["claude-haiku-5"].harnesses == ("claude", "copilot")
    assert models["embedder"].unusable == "Not a chat model (mode embedding)."
    assert models["embedder"].harnesses == ()
    assert found.warnings == ()


def test_litellm_without_model_info_is_silent_and_without_groups_lists_models() -> None:
    gateway = FakeGateway({"/model_group/info": (200, LITELLM_GROUPS)})
    found = discover_models(_target("litellm"), policy=POLICY, transport=gateway.transport)
    assert found.warnings == ()
    assert len(found.models) == 4

    gateway = FakeGateway({"/v1/models": (200, {"data": [{"id": "gpt-6-luna"}]})})
    found = discover_models(_target("litellm", "/v1"), policy=POLICY, transport=gateway.transport)
    assert [m.id for m in found.models] == ["gpt-6-luna"]
    assert "HTTP status 404" in found.warnings[0]


def test_generic_lists_openai_models() -> None:
    gateway = FakeGateway({"/v1/models": (200, {"data": [{"id": "claude-sonnet-5"}]})})
    found = discover_models(_target("generic", "/v1"), policy=POLICY, transport=gateway.transport)
    assert found.models == (DiscoveredModel(id="claude-sonnet-5", wire_api="chat"),)


def test_a_failed_listing_raises_without_the_key(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    gateway = FakeGateway({"/v1/models": (401, {"error": f"bad key {KEY}"})})
    with pytest.raises(GatewayError) as raised:
        discover_models(_target("generic", "/v1"), policy=POLICY, transport=gateway.transport)
    assert raised.value.status == 401
    assert KEY not in str(raised.value)
    assert KEY not in caplog.text


@pytest.mark.parametrize(
    "policy",
    [
        GatewayPolicy(),
        gateway_policy_from_config(
            {"managed_connections": {"allowed_gateway_origins": ["https://other.example.com"]}}
        ),
    ],
)
def test_the_server_calls_only_allowed_gateways(policy: GatewayPolicy) -> None:
    gateway = FakeGateway({})
    with pytest.raises(GatewayError, match="allowed_gateway_origins"):
        discover_models(_target("generic"), policy=policy, transport=gateway.transport)
    with pytest.raises(GatewayError, match="allowed_gateway_origins"):
        run_model_test(_target("generic"), "m", "chat", policy=policy, transport=gateway.transport)
    assert gateway.requests == []


def test_redirects_are_not_followed() -> None:
    gateway = FakeGateway(
        {
            "/v1/models": lambda _r: httpx.Response(
                302, headers={"location": "http://169.254.169.254/"}
            )
        }
    )
    with pytest.raises(GatewayError, match="redirect"):
        discover_models(_target("generic", "/v1"), policy=POLICY, transport=gateway.transport)
    assert gateway.paths() == ["/v1/models"]


@pytest.mark.parametrize(
    "config",
    [
        {"managed_connections": {"allowed_gateway_origins": ["https://gateway.example.com/v1"]}},
        {"managed_connections": {"allowed_gateway_origins": ["ftp://gateway.example.com"]}},
        {"managed_connections": {"allowed_gateway_origins": "https://gateway.example.com"}},
    ],
)
def test_the_allow_list_takes_only_origins(config: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="allowed_gateway_origins"):
        gateway_policy_from_config(config)


def test_the_allow_list_compares_scheme_host_and_port() -> None:
    policy = gateway_policy_from_config(
        {"managed_connections": {"allowed_gateway_origins": ["https://Gateway.example.com:443"]}}
    )
    assert policy.allows("https://gateway.example.com/v1/models")
    assert not policy.allows("http://gateway.example.com/v1/models")
    assert not policy.allows("https://gateway.example.com:8443/v1")
    assert gateway_policy_from_config({}).configured is False


def test_pick_default_prefers_a_small_tier_of_the_right_family() -> None:
    models = (
        DiscoveredModel(id="openai:gpt-6-astra", wire_api="responses"),
        DiscoveredModel(id="openai:gpt-6-luna", wire_api="responses"),
        DiscoveredModel(id="claude-opus-5", wire_api="chat"),
    )
    assert pick_default(models, "codex").id == "openai:gpt-6-luna"
    # No small Claude tier listed: the first suitable.
    assert pick_default(models, "claude").id == "claude-opus-5"
    assert pick_default(models[:2], "claude") is None


def _echo(status: int, body: Any) -> Route:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=body)

    return answer


@pytest.mark.parametrize(
    ("api", "path", "answer", "output"),
    [
        ("responses", "/v1/responses", {"output_text": "OK"}, "OK"),
        ("chat", "/v1/chat/completions", {"choices": [{"message": {"content": "OK"}}]}, "OK"),
        ("messages", "/v1/v1/messages", {"content": [{"type": "text", "text": "OK"}]}, "OK"),
    ],
)
def test_a_model_test_calls_its_api_once(
    api: str, path: str, answer: dict[str, Any], output: str
) -> None:
    gateway = FakeGateway({path: _echo(200, answer)})
    result = run_model_test(
        _target("generic", "/v1"), "m-1", api, policy=POLICY, transport=gateway.transport
    )
    assert (result["ok"], result["reason"], result["output"], result["status"]) == (
        True,
        "ok",
        output,
        200,
    )
    (request,) = gateway.requests
    body = json.loads(request.content)
    assert body["model"] == "m-1"
    assert "tools" not in body
    if api == "responses":
        # A list of input items, as Codex sends them; some gateways refuse a bare string.
        assert body["input"] == [{"role": "user", "content": "Reply with the single word OK."}]
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert ("anthropic-version" in request.headers) is (api == "messages")
    assert KEY not in json.dumps(result)


@pytest.mark.parametrize(
    ("backend", "model", "sent", "path"),
    [
        (
            "archestra",
            "anthropic:claude-haiku-5-5",
            "claude-haiku-5-5",
            "/v1/anthropic/v1/messages",
        ),
        ("litellm", "heroma/claude-haiku-5-5", "heroma/claude-haiku-5-5", "/v1/messages"),
    ],
)
def test_a_messages_test_uses_the_anthropic_url_and_model_name(
    backend: str, model: str, sent: str, path: str
) -> None:
    gateway = FakeGateway({path: _echo(200, {"content": [{"type": "text", "text": "OK"}]})})
    anthropic_url = ORIGIN + ("/v1/anthropic" if backend == "archestra" else "")
    target = GatewayTarget(
        ORIGIN, ORIGIN + "/v1/model-router", backend, KEY, anthropic_base_url=anthropic_url
    )
    result = run_model_test(target, model, "messages", policy=POLICY, transport=gateway.transport)
    assert (result["ok"], result["path"]) == (True, path)
    assert json.loads(gateway.requests[0].content)["model"] == sent


def test_archestra_offers_only_anthropic_provider_models_to_claude() -> None:
    listed = {
        "data": [
            {"id": "anthropic:claude-haiku-5-5", "owned_by": "anthropic"},
            {"id": "github-copilot:claude-haiku-5", "owned_by": "github-copilot"},
        ]
    }
    gateway = FakeGateway({"/v1/model-router/models": (200, listed)})
    discovery = discover_models(
        _target("archestra", "/v1/model-router"), policy=POLICY, transport=gateway.transport
    )
    models = _by_id(discovery.models)
    assert "claude" in models["anthropic:claude-haiku-5-5"].harnesses
    assert "claude" not in models["github-copilot:claude-haiku-5"].harnesses
    assert "copilot" in models["github-copilot:claude-haiku-5"].harnesses


def test_a_403_is_an_access_problem_not_an_api_mismatch() -> None:
    error = {"error": {"message": "Model is not available for this API key"}}
    gateway = FakeGateway({"/v1/chat/completions": (403, error)})
    result = run_model_test(
        _target("generic", "/v1"),
        "claude-opus-5",
        "chat",
        policy=POLICY,
        transport=gateway.transport,
    )
    assert (result["ok"], result["reason"], result["status"]) == (False, "access", 403)
    assert "not available for this API key" in result["error"]


def test_a_route_without_the_api_reports_not_served_and_scrubs_the_key() -> None:
    gateway = FakeGateway({"/v1/v1/messages": (404, {"error": f"no route for {KEY}"})})
    result = run_model_test(
        _target("generic", "/v1"),
        "claude-haiku-5",
        "messages",
        policy=POLICY,
        transport=gateway.transport,
    )
    assert result["reason"] == "not_served"
    assert KEY not in result["error"]


def test_an_unreachable_gateway_is_a_result_not_a_crash() -> None:
    def refuse(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    result = run_model_test(
        _target("generic"), "m", "responses", policy=POLICY, transport=httpx.MockTransport(refuse)
    )
    assert (result["ok"], result["reason"]) == (False, "unreachable")
    assert result["error"] == f"Cannot reach {ORIGIN} (ConnectError)"


def test_a_model_test_reports_the_full_request_path() -> None:
    gateway = FakeGateway({})
    result = run_model_test(
        _target("archestra", "/v1/model-router"),
        "m",
        "responses",
        policy=POLICY,
        transport=gateway.transport,
    )
    assert (result["reason"], result["path"]) == ("not_served", "/v1/model-router/responses")


@pytest.mark.parametrize(
    ("backend", "route", "status", "message"),
    [
        (
            "archestra",
            "/v1/model-router",
            401,
            "The gateway rejected the inference API key (HTTP 401). The inference API key must "
            "be a virtual chat key with providers or subscriptions mapped to it in Archestra; a "
            "personal platform API key (Personal Settings > API Keys) is refused.",
        ),
        ("generic", "/v1", 403, "rejected the inference API key (HTTP 403). Gateway said"),
        (
            "archestra",
            "",
            404,
            "does not exist on the gateway: /models. Archestra uses /v1/model-router",
        ),
        ("generic", "/v2", 404, "does not exist on the gateway: /v2/models. Check the"),
        ("generic", "/v1", 500, "The gateway answered HTTP 500 for /v1/models"),
    ],
)
def test_a_failed_listing_says_what_to_fix(
    backend: str, route: str, status: int, message: str
) -> None:
    listing = "/models" if not route else f"{route}/models"
    gateway = FakeGateway({listing: (status, {"error": f"denied {KEY}"})})
    with pytest.raises(GatewayError) as raised:
        discover_models(_target(backend, route), policy=POLICY, transport=gateway.transport)
    assert message in str(raised.value)
    # The gateway's own text follows, with the key scrubbed.
    assert str(raised.value).endswith("Gateway said: denied ****")
    assert KEY not in str(raised.value)


def test_an_archestra_router_rejection_carries_its_own_message() -> None:
    # The body the model router sends for a personal platform key or an unmapped virtual key.
    refusal = {
        "error": {
            "message": "Model router requests require a mapped virtual API key or LLM OAuth "
            "client access token.",
            "type": "api_authentication_error",
        }
    }
    gateway = FakeGateway({"/v1/model-router/models": (401, refusal)})
    with pytest.raises(GatewayError) as raised:
        discover_models(
            _target("archestra", "/v1/model-router"), policy=POLICY, transport=gateway.transport
        )
    assert str(raised.value).endswith(
        "is refused. Gateway said: Model router requests require a mapped virtual API key "
        "or LLM OAuth client access token."
    )


def test_the_gateway_error_text_is_scrubbed_before_it_is_shortened() -> None:
    # A key straddling the length limit must not leak its first characters.
    noise = "x" * 290
    gateway = FakeGateway({"/v1/models": (401, {"error": {"message": f"{noise} {KEY}"}})})
    with pytest.raises(GatewayError) as raised:
        discover_models(_target("generic", "/v1"), policy=POLICY, transport=gateway.transport)
    assert KEY[:8] not in str(raised.value)


def test_an_unreachable_or_disallowed_gateway_is_named_by_origin() -> None:
    def refuse(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow")

    with pytest.raises(GatewayError, match=f"^Cannot reach {ORIGIN} \\(ConnectTimeout\\)$"):
        discover_models(
            _target("generic", "/v1"), policy=POLICY, transport=httpx.MockTransport(refuse)
        )
    # A request to an origin outside the allow-list names it and the server setting.
    gateway = FakeGateway({})
    elsewhere = GatewayTarget(ORIGIN, "https://other.example.com:8443/v1", "generic", KEY)
    with pytest.raises(GatewayError) as raised:
        discover_models(elsewhere, policy=POLICY, transport=gateway.transport)
    assert str(raised.value) == (
        "The server may not call https://other.example.com:8443: it is not in "
        "managed_connections.allowed_gateway_origins"
    )
    assert gateway.requests == []


def test_a_rejected_reporting_key_is_named_as_such() -> None:
    gateway = FakeGateway(
        {"/v1/model-router/models": (200, ROUTER_MODELS), "/api/llm-models/available": (401, {})}
    )
    found = discover_models(
        _target("archestra", "/v1/model-router", reporting=REPORTING),
        policy=POLICY,
        transport=gateway.transport,
    )
    assert len(found.models) == 4
    assert found.warnings == (
        "The gateway rejected the reporting API key (HTTP 401); model details are unavailable.",
    )
