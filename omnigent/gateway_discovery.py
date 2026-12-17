"""Model discovery and model tests against a managed connection's gateway.

The server calls a gateway only when the operator allows its origin
(``managed_connections.allowed_gateway_origins`` in the server config), never
follows a redirect, and never puts a key in a log, an error or a response.
Discovery reads metadata only; a test sends one fixed prompt to one model.

Sources per backend:

- generic: ``GET <base>/models`` (OpenAI shape).
- archestra: ``GET <base>/models`` (the model router lists ids only), enriched
  with ``GET <root>/api/llm-models/available`` (display name, provider,
  capabilities, endpoints) when the connection has a reporting key.
- litellm: ``GET <root>/model_group/info`` (groups, mode, capabilities), with
  ``GET <root>/v1/model/info`` for display names, backing models and endpoints.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

from omnigent.gateway_models import (
    VendorFamily,
    WireApi,
    backing_name,
    is_cheap_tier,
    served_over_messages,
    suited_harnesses,
    vendor_family,
    wire_api_for,
)

ALLOWED_ORIGINS_KEY = "allowed_gateway_origins"
MODEL_TEST_PROMPT = "Reply with the single word OK."
ModelTestApi = Literal["responses", "chat", "messages"]
MODEL_TEST_APIS: tuple[ModelTestApi, ...] = ("responses", "chat", "messages")

_TIMEOUT_S = 10.0
_MAX_BODY = 4 * 1024 * 1024
_NOT_CHAT = re.compile(r"embed|rerank", re.IGNORECASE)
_ANTHROPIC_VERSION = "2023-06-01"


class GatewayError(Exception):
    """A gateway call failed. The message is safe to show: it never holds a key."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def _origin(url: str) -> tuple[str, str, int | None]:
    from omnigent.managed_connections import gateway_origin

    return gateway_origin(url)


def origin_text(url: str) -> str:
    """The origin of *url* to name in a message, e.g. ``"https://gateway.example.com"``."""
    try:
        scheme, host, port = _origin(url)
    except ValueError:
        return "an invalid URL"
    default = {"https": 443, "http": 80}.get(scheme)
    return f"{scheme}://{host}" if port in (None, default) else f"{scheme}://{host}:{port}"


#: Why an Archestra model router refuses a key: shown on its 401 and 403.
ARCHESTRA_KEY_HINT = (
    "The inference API key must be a virtual chat key with providers or subscriptions mapped "
    "to it in Archestra; a personal platform API key (Personal Settings > API Keys) is refused."
)


def inference_failure(status: int, url: str, backend: str, detail: str = "") -> str:
    """What to fix after the inference API key's call to *url* failed with HTTP *status*.

    :param url: The request URL; only its path is named, never a key.
    :param backend: ``generic``, ``litellm`` or ``archestra``.
    :param detail: The gateway's own error text, already scrubbed of keys.
    """
    from omnigent.managed_connections import ARCHESTRA_ROUTE

    path = urlsplit(url).path
    if status in (401, 403):
        message = f"The gateway rejected the inference API key (HTTP {status})."
        if backend == "archestra":
            # The router refuses a personal platform key and a virtual key with nothing mapped.
            message += f" {ARCHESTRA_KEY_HINT}"
    elif status == 404:
        hint = (
            f"Archestra uses {ARCHESTRA_ROUTE}, or {ARCHESTRA_ROUTE}/<agent ID> for an agent."
            if backend == "archestra"
            else "Check the gateway URL and route."
        )
        message = f"This route does not exist on the gateway: {path}. {hint}"
    else:
        message = f"The gateway answered HTTP {status} for {path}."
    detail = detail.strip()
    return f"{message} Gateway said: {detail}" if detail else message


@dataclass(frozen=True)
class GatewayPolicy:
    """The gateway origins the operator lets the server call.

    Empty means not configured: connections can still be saved, but the server
    calls no gateway (no discovery, no test, no automatic models).

    :param allowed_origins: ``(scheme, host, port)`` tuples, e.g.
        ``("https", "gateway.example.com", 443)``.
    """

    allowed_origins: frozenset[tuple[str, str, int | None]] = frozenset()

    @property
    def configured(self) -> bool:
        return bool(self.allowed_origins)

    def allows(self, url: str) -> bool:
        """Whether the server may send a request to *url*; false when it cannot be read."""
        try:
            return _origin(url) in self.allowed_origins
        except ValueError:
            return False

    def save_problem(self, gateway_url: str) -> str | None:
        """Why a connection to *gateway_url* cannot be saved, or ``None``."""
        if self.configured and not self.allows(gateway_url):
            return (
                "This gateway is not on the server's list of allowed gateways "
                "(managed_connections.allowed_gateway_origins)"
            )
        return None

    def call_problem(self, gateway_url: str) -> str | None:
        """Why the server cannot call *gateway_url*, or ``None``."""
        if not self.configured:
            return (
                "The server operator has not allowed any gateway for discovery "
                "(managed_connections.allowed_gateway_origins)"
            )
        return self.save_problem(gateway_url)


def gateway_policy_from_config(config: Mapping[str, Any]) -> GatewayPolicy:
    """Read ``managed_connections.allowed_gateway_origins`` from the server config.

    :param config: The resolved server config, e.g.
        ``{"managed_connections": {"allowed_gateway_origins": ["https://gateway.example.com"]}}``.
    :raises ValueError: When an entry is not an http(s) origin without a path.
    """
    section = config.get("managed_connections") or {}
    if not isinstance(section, Mapping):
        raise ValueError("managed_connections must be a mapping")
    raw = section.get(ALLOWED_ORIGINS_KEY) or []
    if not isinstance(raw, list):
        raise ValueError(f"managed_connections.{ALLOWED_ORIGINS_KEY} must be a list")
    origins: set[tuple[str, str, int | None]] = set()
    for entry in raw:
        if not isinstance(entry, str):
            raise ValueError(f"{ALLOWED_ORIGINS_KEY} entries must be strings")
        scheme, host, port = _origin(entry.strip())
        path = re.sub(r"^[a-z]+://[^/]*", "", entry.strip(), flags=re.IGNORECASE)
        if scheme not in ("http", "https") or not host or path.strip("/"):
            raise ValueError(
                f"{ALLOWED_ORIGINS_KEY} entries must be origins such as https://gateway.example.com"
            )
        origins.add((scheme, host, port))
    return GatewayPolicy(frozenset(origins))


@dataclass(frozen=True)
class DiscoveredModel:
    """A model the gateway lists, classified for the harnesses.

    :param id: The id the gateway serves it under, e.g. ``"openai:gpt-6-luna"``.
    :param backing_model: The vendor model behind an alias, when known.
    :param unusable: Why it cannot serve a harness (not a chat model, disabled), or ``None``.
    """

    id: str
    display_name: str | None = None
    provider: str | None = None
    backing_model: str | None = None
    wire_api: WireApi | None = None
    tools: bool | None = None
    vision: bool | None = None
    reasoning: bool | None = None
    context_window: int | None = None
    unusable: str | None = None
    messages_api: bool = True

    @property
    def vendor(self) -> VendorFamily:
        return vendor_family(self.backing_model or self.id)

    @property
    def harnesses(self) -> tuple[str, ...]:
        """The harness families this model suits."""
        if self.unusable:
            return ()
        suited = suited_harnesses(self.vendor, self.wire_api)
        return suited if self.messages_api else tuple(h for h in suited if h != "claude")

    def to_response(self, allowed: Sequence[str]) -> dict[str, Any]:
        """The API form, with the suited harnesses the connection allows."""
        return {
            "id": self.id,
            "display_name": self.display_name,
            "provider": self.provider,
            "backing_model": self.backing_model,
            "vendor_family": self.vendor,
            "wire_api": self.wire_api,
            "tools": self.tools,
            "vision": self.vision,
            "reasoning": self.reasoning,
            "context_window": self.context_window,
            "unusable": self.unusable,
            "harnesses": [h for h in self.harnesses if h in allowed],
        }


@dataclass(frozen=True)
class Discovery:
    """A discovery result: the models and warnings about missing optional metadata."""

    models: tuple[DiscoveredModel, ...]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class GatewayTarget:
    """What a gateway call needs from a connection. Keys are excluded from ``repr``."""

    gateway_url: str
    base_url: str
    backend: str
    api_key: str = field(repr=False)
    reporting_key: str | None = field(default=None, repr=False)
    anthropic_base_url: str = ""

    @property
    def root(self) -> str:
        """The gateway's root, without an inference route such as ``/v1/model-router``."""
        from omnigent.managed_connections import gateway_root

        return gateway_root(self.gateway_url)


class _Gateway:
    """An HTTP client bound to the policy; errors are scrubbed of the keys."""

    def __init__(
        self,
        target: GatewayTarget,
        policy: GatewayPolicy,
        transport: httpx.BaseTransport | None,
        timeout: float,
    ) -> None:
        self._target = target
        self._policy = policy
        self._client = httpx.Client(
            transport=transport, timeout=timeout, follow_redirects=False, trust_env=False
        )

    def __enter__(self) -> _Gateway:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._client.close()

    def scrub(self, text: str) -> str:
        for secret in (self._target.api_key, self._target.reporting_key):
            if secret:
                text = text.replace(secret, "****")
        return text

    def send(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        body: Mapping[str, Any] | None = None,
    ) -> httpx.Response:
        if not self._policy.allows(url):
            raise GatewayError(
                f"The server may not call {origin_text(url)}: it is not in "
                "managed_connections.allowed_gateway_origins"
            )
        try:
            response = self._client.request(method, url, headers=dict(headers), json=body)
        except httpx.InvalidURL:
            raise GatewayError("The gateway URL is invalid") from None
        except httpx.HTTPError as exc:
            raise GatewayError(f"Cannot reach {origin_text(url)} ({type(exc).__name__})") from None
        if response.is_redirect:
            raise GatewayError(
                f"The gateway answered with a redirect ({response.status_code}); "
                "redirects are not followed",
                status=response.status_code,
            )
        if len(response.content) > _MAX_BODY:
            raise GatewayError("The gateway's answer is too large")
        return response

    def error_detail(self, response: httpx.Response) -> str:
        """The gateway's error text for a message: keys scrubbed, one line, at most 300 chars."""
        return " ".join(self.scrub(_error_text(response)).split())[:300]

    def get_json(self, url: str, authorization: str) -> tuple[int, Any]:
        response = self.send("GET", url, headers={"Authorization": authorization})
        if response.status_code != 200:
            return response.status_code, None
        try:
            return 200, response.json()
        except ValueError:
            return 200, None


def _bearer(key: str) -> str:
    return f"Bearer {key}"


def _text(value: object, limit: int = 200) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > limit or any(ord(c) < 32 for c in text):
        return None
    return text


def _flag(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _positive(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if value > 0 else None


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _strings(value: object) -> list[str] | None:
    if not isinstance(value, list):
        return None
    return [item for item in value if isinstance(item, str)]


def _data_rows(body: object) -> list[Mapping[str, Any]] | None:
    if not isinstance(body, Mapping) or not isinstance(body.get("data"), list):
        return None
    return [row for row in body["data"] if isinstance(row, Mapping)]


def _list_models(gateway: _Gateway, target: GatewayTarget, what: str) -> list[DiscoveredModel]:
    url = f"{target.base_url}/models"
    response = gateway.send("GET", url, headers={"Authorization": _bearer(target.api_key)})
    status = response.status_code
    if status != 200:
        detail = gateway.error_detail(response)
        raise GatewayError(inference_failure(status, url, target.backend, detail), status=status)
    try:
        body = response.json()
    except ValueError:
        body = None
    rows = _data_rows(body)
    if rows is None:
        raise GatewayError(f"{what} returned an unreadable model list")
    models: list[DiscoveredModel] = []
    for row in rows:
        model_id = _text(row.get("id"), limit=128)
        if model_id is None or _NOT_CHAT.search(backing_name(model_id)):
            continue
        vendor = vendor_family(model_id)
        models.append(
            DiscoveredModel(
                id=model_id,
                provider=_text(row.get("owned_by")),
                wire_api=wire_api_for(vendor),
            )
        )
    return models


def _archestra_catalog(
    gateway: _Gateway, target: GatewayTarget, warnings: list[str]
) -> list[Mapping[str, Any]]:
    """Archestra's model catalogue, read with the reporting key; empty when unavailable."""
    if not target.reporting_key:
        warnings.append(
            "Model details (display names, capabilities) need the connection's "
            "reporting API key (an Archestra personal platform key)."
        )
        return []
    url = f"{target.root}/api/llm-models/available"
    try:
        status, body = gateway.get_json(url, target.reporting_key)
        if status in (401, 403):
            status, body = gateway.get_json(url, _bearer(target.reporting_key))
    except GatewayError as exc:
        warnings.append(f"Model details are unavailable: {gateway.scrub(str(exc))}.")
        return []
    if status in (401, 403):
        warnings.append(
            f"The gateway rejected the reporting API key (HTTP {status}); "
            "model details are unavailable."
        )
        return []
    if status != 200 or not isinstance(body, list):
        warnings.append(f"Model details are unavailable (HTTP status {status}).")
        return []
    return [entry for entry in body if isinstance(entry, Mapping)]


def _archestra_entry(
    model_id: str, catalog: Iterable[Mapping[str, Any]]
) -> Mapping[str, Any] | None:
    provider, _, name = model_id.rpartition(":")
    for entry in catalog:
        if entry.get("id") == name and (not provider or entry.get("provider") == provider):
            return entry
    return None


def _discover_archestra(gateway: _Gateway, target: GatewayTarget) -> Discovery:
    warnings: list[str] = []
    listed = _list_models(gateway, target, "Archestra")
    catalog = _archestra_catalog(gateway, target, warnings)
    models: list[DiscoveredModel] = []
    for model in listed:
        # Only the anthropic: provider is served over Messages, not github-copilot:claude-*.
        messages_api = served_over_messages("archestra", model.id)
        entry = _archestra_entry(model.id, catalog)
        if entry is None:
            models.append(replace(model, messages_api=messages_api))
            continue
        caps = _mapping(entry.get("capabilities"))
        provider = _text(entry.get("provider")) or model.provider
        backing = _text(entry.get("id"), limit=128)
        endpoints = _strings(caps.get("supportedEndpoints")) or None
        if (
            endpoints is None
            and provider == "azure"
            and vendor_family(backing or model.id) == "anthropic"
        ):
            endpoints = ["/responses"]  # Claude on Microsoft Foundry answers over Responses only
        modalities = _strings(caps.get("inputModalities"))
        disabled = entry.get("isEnabled") is False or entry.get("available") is False
        models.append(
            DiscoveredModel(
                id=model.id,
                display_name=_text(entry.get("displayName")),
                provider=provider,
                backing_model=backing,
                wire_api=wire_api_for(vendor_family(backing or model.id), endpoints=endpoints),
                tools=_flag(caps.get("supportsToolCalling")),
                vision=None if modalities is None else "image" in modalities,
                reasoning=_flag(caps.get("supportsReasoningEffort")),
                context_window=_positive(caps.get("contextLength")),
                unusable="The model is disabled." if disabled else None,
                messages_api=messages_api,
            )
        )
    return Discovery(tuple(models), tuple(warnings))


def _litellm_details(
    gateway: _Gateway, target: GatewayTarget, warnings: list[str]
) -> dict[str, dict[str, Any]]:
    """Per group: display name, backing model and endpoints from ``/v1/model/info``."""
    try:
        status, body = gateway.get_json(f"{target.root}/v1/model/info", _bearer(target.api_key))
    except GatewayError as exc:
        warnings.append(f"Model details are unavailable: {gateway.scrub(str(exc))}.")
        return {}
    if status in (404, 405):
        return {}
    rows = _data_rows(body)
    if status != 200 or rows is None:
        warnings.append(f"Model details are unavailable (HTTP status {status}).")
        return {}
    details: dict[str, dict[str, Any]] = {}
    for row in rows:
        group = _text(row.get("model_name"), limit=128)
        if group is None:
            continue
        info = _mapping(row.get("model_info"))
        params = _mapping(row.get("litellm_params"))
        backing = _text(info.get("base_model"), limit=128) or _text(params.get("model"), limit=128)
        if backing and backing.startswith("os.environ/"):
            backing = None
        endpoints = _strings(info.get("supported_endpoints"))
        entry = details.setdefault(group, {"backings": set(), "endpoints": None, "label": None})
        if backing:
            entry["backings"].add(backing)
        if endpoints is not None:
            # Several deployments behind one alias: only endpoints all of them serve.
            declared = set(endpoints)
            entry["endpoints"] = (
                declared if entry["endpoints"] is None else entry["endpoints"] & declared
            )
        entry["label"] = entry["label"] or _text(info.get("display_name"))
    return details


def _discover_litellm(gateway: _Gateway, target: GatewayTarget) -> Discovery:
    warnings: list[str] = []
    status, body = gateway.get_json(f"{target.root}/model_group/info", _bearer(target.api_key))
    rows = _data_rows(body) if status == 200 else None
    if rows is None:
        warnings.append(
            f"LiteLLM model groups are unavailable (HTTP status {status}); listed models only."
        )
        return Discovery(tuple(_list_models(gateway, target, "LiteLLM")), tuple(warnings))
    details = _litellm_details(gateway, target, warnings)
    models: list[DiscoveredModel] = []
    for row in rows:
        group = _text(row.get("model_group"), limit=128)
        if group is None:
            continue
        detail = details.get(group, {})
        backings = detail.get("backings") or set()
        backing = next(iter(backings)) if len(backings) == 1 else None
        mode = _text(row.get("mode"))
        unusable = (
            f"Not a chat model (mode {mode})." if mode not in (None, "chat", "responses") else None
        )
        endpoints = detail.get("endpoints")
        models.append(
            DiscoveredModel(
                id=group,
                display_name=detail.get("label"),
                provider=", ".join(_strings(row.get("providers")) or []) or None,
                backing_model=backing,
                wire_api=wire_api_for(
                    vendor_family(backing or group), mode=mode, endpoints=endpoints
                ),
                tools=_flag(row.get("supports_function_calling")),
                vision=_flag(row.get("supports_vision")),
                reasoning=_flag(row.get("supports_reasoning")),
                context_window=_positive(row.get("max_input_tokens")),
                unusable=unusable,
            )
        )
    return Discovery(tuple(models), tuple(warnings))


def discover_models(
    target: GatewayTarget,
    *,
    policy: GatewayPolicy,
    transport: httpx.BaseTransport | None = None,
    timeout: float = _TIMEOUT_S,
) -> Discovery:
    """List and classify what the gateway serves with the connection's inference key.

    :param target: The connection's gateway and keys.
    :param policy: The operator's allowed gateways.
    :param transport: Optional HTTP transport (tests inject a fake gateway).
    :raises GatewayError: When the gateway is not allowed or its model list fails.
    """
    problem = policy.call_problem(target.gateway_url)
    if problem:
        raise GatewayError(problem)
    with _Gateway(target, policy, transport, timeout) as gateway:
        try:
            if target.backend == "archestra":
                return _discover_archestra(gateway, target)
            if target.backend == "litellm":
                return _discover_litellm(gateway, target)
            return Discovery(tuple(_list_models(gateway, target, "The gateway")))
        except GatewayError as exc:
            raise GatewayError(gateway.scrub(str(exc)), status=exc.status) from None


def pick_default(models: Iterable[DiscoveredModel], family: str) -> DiscoveredModel | None:
    """The cheapest sensible model for *family*: a small tier if listed, else the first suitable.

    :param models: Discovered models, in the gateway's order.
    :param family: ``"claude"``, ``"codex"`` or ``"copilot"``.
    """
    suitable = [m for m in models if family in m.harnesses]
    cheap = [m for m in suitable if is_cheap_tier(m.backing_model or m.id)]
    return (cheap or suitable or [None])[0]


def _model_test_request(api: ModelTestApi, model: str) -> tuple[str, dict[str, Any]]:
    if api == "responses":
        # Some gateways take only a list of input items, as Codex sends them.
        return "/responses", {
            "model": model,
            "input": [{"role": "user", "content": MODEL_TEST_PROMPT}],
            "max_output_tokens": 16,
        }
    if api == "chat":
        return "/chat/completions", {
            "model": model,
            "messages": [{"role": "user", "content": MODEL_TEST_PROMPT}],
            "max_tokens": 16,
        }
    return "/v1/messages", {
        "model": model,
        "max_tokens": 16,
        "messages": [{"role": "user", "content": MODEL_TEST_PROMPT}],
    }


def _output_text(api: ModelTestApi, body: object) -> str | None:
    if not isinstance(body, Mapping):
        return None
    if api == "responses":
        if isinstance(body.get("output_text"), str):
            return body["output_text"]
        for item in body.get("output") or ():
            for part in (item.get("content") or ()) if isinstance(item, Mapping) else ():
                if isinstance(part, Mapping) and isinstance(part.get("text"), str):
                    return part["text"]
        return None
    if api == "chat":
        choices = body.get("choices") or [{}]
        message = choices[0].get("message") if isinstance(choices[0], Mapping) else None
        content = message.get("content") if isinstance(message, Mapping) else None
        return content if isinstance(content, str) else None
    for part in body.get("content") or ():
        if isinstance(part, Mapping) and isinstance(part.get("text"), str):
            return part["text"]
    return None


def _error_text(response: httpx.Response) -> str:
    """The gateway's own error text, untruncated: scrub keys before shortening it."""
    try:
        body = response.json()
    except ValueError:
        return response.text
    error = body.get("error") if isinstance(body, Mapping) else None
    if isinstance(error, Mapping) and isinstance(error.get("message"), str):
        return error["message"]
    if isinstance(error, str):
        return error
    return str(body) if body else ""


def _failure_reason(status: int) -> str:
    if status == 401:
        return "auth"
    if status == 403:
        # A key may list models it cannot call: not a sign of the wrong API.
        return "access"
    if status in (404, 405):
        return "not_served"
    return "rejected" if status < 500 else "gateway_error"


def run_model_test(
    target: GatewayTarget,
    model: str,
    api: ModelTestApi,
    *,
    policy: GatewayPolicy,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Send one fixed prompt to *model* over *api* and report what happened.

    ``messages`` is the Anthropic Messages call Claude Code makes at
    ``<base>/v1/messages``; ``responses`` and ``chat`` are the OpenAI APIs.

    :param target: The connection's gateway and keys.
    :param model: The model id to call.
    :param api: ``"responses"``, ``"chat"`` or ``"messages"``.
    :returns: ``{"ok", "api", "path", "status", "reason", "output", "error", "latency_ms"}``;
        ``path`` is the request path, e.g. ``"/v1/model-router/responses"``.
    :raises GatewayError: When the server may not call the gateway.
    """
    problem = policy.call_problem(target.gateway_url)
    if problem:
        raise GatewayError(problem)
    if api == "messages":
        from omnigent.managed_connections import anthropic_model_name

        model = anthropic_model_name(target.backend, model)
        # Claude Code appends /v1/messages to ANTHROPIC_BASE_URL.
        base_url = target.anthropic_base_url or target.base_url
    else:
        base_url = target.base_url
    suffix, body = _model_test_request(api, model)
    url = f"{base_url}{suffix}"
    headers = {"Authorization": _bearer(target.api_key), "Content-Type": "application/json"}
    if api == "messages":
        headers["anthropic-version"] = _ANTHROPIC_VERSION
    result: dict[str, Any] = {"ok": False, "api": api, "model": model, "path": urlsplit(url).path}
    started = time.monotonic()
    with _Gateway(target, policy, transport, timeout) as gateway:
        try:
            response = gateway.send("POST", url, headers=headers, body=body)
        except GatewayError as exc:
            return {
                **result,
                "status": exc.status,
                "reason": "unreachable",
                "error": gateway.scrub(str(exc)),
            }
        result["status"] = response.status_code
        result["latency_ms"] = int((time.monotonic() - started) * 1000)
        if response.status_code // 100 == 2:
            try:
                output = _output_text(api, response.json())
            except ValueError:
                output = None
            text = gateway.scrub(output or "")[:200]
            return {**result, "ok": True, "reason": "ok", "output": text}
        return {
            **result,
            "reason": _failure_reason(response.status_code),
            "error": gateway.error_detail(response),
        }
