"""Server-managed connections: gateway access whose key lives on the server.

A connection holds a gateway URL, backend, route, model list and a write-only
``api_key``, the inference API key used for discovery, tests and every session
(plus an optional ``budget_key``, the reporting API key, used only for model
details and usage, never for inference). It is stored in
the encrypted ``connections`` credential store: the secret in ``secret_enc``,
everything else as metadata. A *personal* connection belongs to its creator; a
*shared* connection is created by a server admin and can be bound by any
user's project.

A personal Archestra connection can name ``passthrough_families``: harness
families that keep the person's own login on the host, with the connection's one
``passthrough_key`` only naming the person to the gateway. Every other family of
``harnesses`` uses ``api_key``. The two keys are never used in each other's place.

Keys are accepted on create and update and never returned: callers see
:func:`mask_secret` output only. :meth:`ManagedConnections.secrets` is the one
read of the plaintext, used by the credential broker at harness start.
"""

from __future__ import annotations

import ipaddress
import re
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.gateway_models import (
    AUTH_MODES,
    AUTH_SUBSCRIPTION,
    AUTH_VIRTUAL_KEY,
    CONNECTION_KEY_MISSING,
    FAMILY_LABELS,
    HARNESS_FAMILIES,
    PASSTHROUGH_BACKEND,
    PASSTHROUGH_FAMILIES,
    PASSTHROUGH_KEY_MISSING,
    model_families,
    models_for_family,
    passthrough_capable_families,
    served_over_messages,
)
from omnigent.managed_connection_store import STORE_PROVIDER as STORE_PROVIDER
from omnigent.managed_connection_store import ManagedConnectionStore
from omnigent.stores.credential_store.sqlalchemy_store import CredentialStore

if TYPE_CHECKING:
    import httpx

    from omnigent.entities import ProviderConnection
    from omnigent.gateway_discovery import GatewayPolicy, GatewayTarget, ModelTestApi
    from omnigent.project_connections import ProjectConnection

#: Owner of shared connections; no real account uses it.
SHARED_OWNER = "__omnigent_shared__"
LOCAL_OWNER = "local"

BACKENDS = ("generic", "litellm", "archestra")
WIRE_APIS = ("chat", "responses")
#: The route an Archestra connection without its own route calls: the model router.
#: An agent's router is ``/v1/model-router/<agent ID>``, stored as the route.
ARCHESTRA_ROUTE = "/v1/model-router"
_VERSIONED_PATH = re.compile(r"/v1(/|$)")
#: Connection fields whose change can change which models the gateway serves.
GATEWAY_FIELDS = {
    "gateway_url",
    "backend",
    "route",
    "api_key",
    "passthrough_key",
    "budget_key",
    "model_allowlists",
    "models",
    "harnesses",
    "passthrough_families",
}
#: The write-only keys of a connection, as named in a request and in the stored secret.
SECRET_FIELDS = ("api_key", "passthrough_key", "budget_key")
#: How long a failed automatic model pick waits before a session or picker retries it.
_AUTO_RETRY_S = 60.0

_CREATE_FIELDS = {
    "name",
    "gateway_url",
    "backend",
    "route",
    "model_allowlists",
    "models",
    "harnesses",
    "passthrough_families",
    "api_key",
    "passthrough_key",
    "budget_key",
    "shared",
    "auth_mode",
}
_MODEL_FIELDS = {
    "id",
    "display_name",
    "default",
    "wire_api",
    "context_window",
    "vision",
    "harnesses",
    "auto",
}
_NO_DISCOVERY = (
    "Every harness of this connection uses the passthrough key and keeps its own login, "
    "which the server does not hold, so there is no model list to discover. List the model "
    "names to offer, or leave the list empty to use each harness's own default."
)
_NO_TEST = (
    "Every harness of this connection uses the passthrough key and keeps its own login, "
    "which only your host has, so it cannot be tested from the server. Start a session to "
    "check it."
)
_MAX_KEY = 4096
_MAX_MODELS = 64
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")


class ManagedConnectionError(OmnigentError):
    """A managed connection is invalid or unavailable."""

    def __init__(self, message: str, *, code: str = ErrorCode.INVALID_INPUT) -> None:
        """
        :param message: The reason, shown to the user as is. Never contains a key.
        :param code: The API error code, an ``ErrorCode`` value.
        """
        super().__init__(message, code=code)


def effective_route(backend: str, gateway_url: str, route: str) -> str:
    """The route a connection's calls use.

    An empty route on an ``archestra`` connection means the model router
    (``/v1/model-router``), unless the gateway URL already names a ``/v1`` path.

    :param backend: ``generic``, ``litellm`` or ``archestra``.
    :param gateway_url: e.g. ``"https://gateway.example.com"``.
    :param route: The stored route, e.g. ``""`` or ``"/v1/model-router/agent-1"``.
    """
    if route or backend != "archestra" or _VERSIONED_PATH.search(urlsplit(gateway_url).path):
        return route
    return ARCHESTRA_ROUTE


_GATEWAY_ROUTE = re.compile(r"/v1(/.*)?$")
#: Archestra's Anthropic proxy, below the gateway root; Claude Code appends ``/v1/messages``.
ARCHESTRA_ANTHROPIC_ROUTE = "/v1/anthropic"
#: Archestra's OpenAI proxy, which a Codex session on its own login calls (``/responses``).
ARCHESTRA_OPENAI_ROUTE = "/v1/openai"
#: Archestra's GitHub Copilot proxy, which a Copilot session on its own sign-in calls.
ARCHESTRA_COPILOT_ROUTE = "/v1/github-copilot"
_ARCHESTRA_PROFILE_ROUTE = re.compile(
    r"/v1/(?:model-router|anthropic|openai|github-copilot)/"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$",
    re.IGNORECASE,
)


def gateway_root(gateway_url: str) -> str:
    """The gateway's root, without an inference route such as ``/v1/model-router``."""
    return _GATEWAY_ROUTE.sub("", gateway_url.rstrip("/"))


def anthropic_base_url(backend: str, gateway_url: str, route: str) -> str:
    """The base URL Claude Code calls, which appends ``/v1/messages`` to it.

    Archestra's model router serves only OpenAI APIs; its Anthropic proxy is
    ``<root>/v1/anthropic``, or ``<root>/v1/anthropic/<profile id>`` when the
    route names an agent by UUID (router and proxy share the profile id space).
    LiteLLM and generic gateways serve ``/v1/messages`` at their root.

    :param backend: ``generic``, ``litellm`` or ``archestra``.
    :param gateway_url: e.g. ``"https://gateway.example.com"``.
    :param route: The stored route, e.g. ``""`` or ``"/v1/model-router/<agent UUID>"``.
    """
    full = gateway_url.rstrip("/") + effective_route(backend, gateway_url, route)
    if backend != "archestra":
        return gateway_root(full)
    return _archestra_provider_url(full, ARCHESTRA_ANTHROPIC_ROUTE)


def _archestra_provider_url(full_url: str, provider_route: str) -> str:
    """An Archestra provider proxy below the gateway root, keeping the profile of *full_url*."""
    profile = _ARCHESTRA_PROFILE_ROUTE.search(full_url)
    return f"{gateway_root(full_url)}{provider_route}" + (
        f"/{profile.group(1)}" if profile else ""
    )


def openai_base_url(backend: str, gateway_url: str, route: str) -> str:
    """The base URL a Codex session on its own login calls; empty off Archestra.

    Archestra's model router takes only its own virtual keys; a harness that sends its
    own OpenAI or ChatGPT login goes to the OpenAI proxy, ``<root>/v1/openai`` (with
    ``/<profile id>`` when the route names one), as Archestra's Codex setup configures.

    :param backend: ``generic``, ``litellm`` or ``archestra``.
    :param gateway_url: e.g. ``"https://gateway.example.com"``.
    :param route: The stored route, e.g. ``""`` or ``"/v1/model-router/<agent UUID>"``.
    """
    if backend != "archestra":
        return ""
    full = gateway_url.rstrip("/") + effective_route(backend, gateway_url, route)
    return _archestra_provider_url(full, ARCHESTRA_OPENAI_ROUTE)


def copilot_base_url(backend: str, gateway_url: str, route: str) -> str:
    """The base URL a Copilot session on its own GitHub sign-in calls; empty off Archestra.

    Archestra's GitHub Copilot proxy, ``<root>/v1/github-copilot`` (with ``/<profile id>``
    when the route names one), takes the person's GitHub token as the bearer, as
    Archestra's Copilot CLI setup configures.

    :param backend: ``generic``, ``litellm`` or ``archestra``.
    :param gateway_url: e.g. ``"https://gateway.example.com"``.
    :param route: The stored route, e.g. ``""`` or ``"/v1/model-router/<agent UUID>"``.
    """
    if backend != "archestra":
        return ""
    full = gateway_url.rstrip("/") + effective_route(backend, gateway_url, route)
    return _archestra_provider_url(full, ARCHESTRA_COPILOT_ROUTE)


def anthropic_model_name(backend: str, model_id: str) -> str:
    """The model name Claude Code sends: Archestra's proxy takes the bare name.

    LiteLLM requires the full model group name exactly as listed.

    :param backend: ``generic``, ``litellm`` or ``archestra``.
    :param model_id: The stored id, e.g. ``"anthropic:claude-haiku-5-5"``.
    """
    return model_id.rpartition(":")[2] if backend == "archestra" else model_id


def attribution_headers(
    backend: str, *, project_id: str | None, session_id: str
) -> dict[str, str]:
    """Reporting headers for a session's gateway calls, from server-owned ids only.

    LiteLLM: one tag per project (the header splits on commas) and the session id.
    Archestra: the session id only; its agent attribution (``X-Archestra-Agent-Id``,
    ``X-Archestra-Meta``) is left to the gateway's own client detection, and project
    grouping there is a per-connection profile route. Other gateways get none.

    :param backend: ``generic``, ``litellm`` or ``archestra``.
    :param project_id: The session's project, or ``None``.
    :param session_id: The session making the call.
    """
    if backend == "litellm":
        headers = {"x-litellm-session-id": session_id}
        if project_id:
            headers["x-litellm-tags"] = f"omnigent-project:{project_id}"
        return headers
    if backend == "archestra":
        return {"X-Archestra-Session-Id": session_id}
    return {}


def mask_secret(value: str | None) -> str | None:
    """A display form of a key that does not reveal it, or ``None`` when unset.

    :param value: The key, e.g. ``"sk-1234567890abcdef"``.
    """
    if not value:
        return None
    return f"****{value[-4:]}" if len(value) >= 16 else "****"


@dataclass(frozen=True)
class ManagedConnection:
    """A connection as shown to clients: no key material.

    :param id: Stable id, a UUID hex string.
    :param name: Display name, often the project name.
    :param shared: Server-scoped (admin-created) rather than personal.
    :param owner: Creator's user id; ``None`` for a shared connection.
    :param gateway_url: Gateway base URL, e.g. ``"https://gateway.example.com"``.
    :param backend: ``generic``, ``litellm`` or ``archestra``.
    :param route: Optional path appended to the gateway URL; see :func:`effective_route`.
    :param models: Model entries (``id`` plus optional display and wire fields).
    :param harnesses: Harness families allowed to use it.
    :param api_key_masked: Masked inference API key, or ``None``.
    :param budget_key_masked: Masked reporting API key, or ``None``.
    :param passthrough_families: The families of ``harnesses`` that keep the person's
        own login and send the passthrough key, e.g. ``("claude", "codex")``.
    :param passthrough_key_masked: Masked passthrough key, or ``None``.
    :param auto_models: The last automatic model pick: ``status`` (``ok``,
        ``failed`` or ``unavailable``), ``message`` and ``checked_at``; ``None``
        when every harness has configured models.
    """

    id: str
    name: str
    shared: bool
    owner: str | None
    gateway_url: str
    backend: str
    route: str
    models: tuple[dict[str, Any], ...]
    harnesses: tuple[str, ...]
    api_key_masked: str | None
    budget_key_masked: str | None
    created_at: int | None = None
    updated_at: int | None = None
    auto_models: dict[str, Any] | None = None
    passthrough_families: tuple[str, ...] = ()
    passthrough_key_masked: str | None = None
    model_allowlists: tuple[str, ...] = ()
    catalog: tuple[dict[str, Any], ...] | None = None

    @property
    def native_catalog_families(self) -> tuple[str, ...]:
        """Passthrough harnesses with a native catalog; Copilot needs BYOK models."""
        return tuple(f for f in self.passthrough_families if f != "copilot")

    def effective_models(self) -> tuple[dict[str, Any], ...]:
        """Use the last discovery until it can be refreshed, or saved models before discovery."""
        if self.catalog is None and not self.native_catalog_families:
            return self.models
        result = []
        configured = self.configured_models
        native_families = self.native_catalog_families
        for family in self.harnesses:
            if family in native_families:
                continue
            if self.catalog is None or family in self.passthrough_families:
                result.extend(
                    {**m, "harnesses": [family]} for m in models_for_family(self.models, family)
                )
                continue
            saved = {m["id"]: m for m in models_for_family(configured, family)}
            listed = {m["id"]: m for m in models_for_family(self.catalog, family)}
            if saved and family in self.model_allowlists:
                for model_id, entry in saved.items():
                    details = {
                        key: value
                        for key, value in listed.get(model_id, {}).items()
                        if key not in ("auto", "default")
                    }
                    result.append({**details, **entry, "harnesses": [family]})
                continue
            if not listed:  # The gateway lists none: offer what is saved.
                listed = {m["id"]: m for m in models_for_family(self.models, family)}
            for model_id, model in listed.items():
                entry = saved.get(model_id, {})
                overrides = {
                    k: entry[k]
                    for k in ("display_name", "wire_api", "vision", "context_window")
                    if k in entry
                }
                result.append({**model, **overrides, "harnesses": [family]})
        return tuple(result)

    @property
    def inference_families(self) -> tuple[str, ...]:
        """The served families whose sessions send the inference API key."""
        return tuple(f for f in self.harnesses if f not in self.passthrough_families)

    @property
    def auth_mode(self) -> str:
        """The pre-``passthrough_families`` name of a Claude-only passthrough connection."""
        claude_only = self.harnesses == ("claude",) and self.passthrough_families == ("claude",)
        return AUTH_SUBSCRIPTION if claude_only else AUTH_VIRTUAL_KEY

    @property
    def openai_base_url(self) -> str:
        """The base URL Codex calls on its own login; see :func:`openai_base_url`."""
        return openai_base_url(self.backend, self.gateway_url, self.route)

    @property
    def copilot_base_url(self) -> str:
        """The base URL Copilot calls on its own sign-in; see :func:`copilot_base_url`."""
        return copilot_base_url(self.backend, self.gateway_url, self.route)

    @property
    def base_url(self) -> str:
        """The URL discovery, tests and harnesses call: gateway URL plus effective route."""
        return self.gateway_url.rstrip("/") + effective_route(
            self.backend, self.gateway_url, self.route
        )

    @property
    def anthropic_base_url(self) -> str:
        """The base URL Claude Code calls; see :func:`anthropic_base_url`."""
        return anthropic_base_url(self.backend, self.gateway_url, self.route)

    def delivered_models(self) -> list[dict[str, Any]]:
        """The model entries as delivered to a runner: each with the name Claude Code sends."""
        return [
            {**m, "anthropic_id": anthropic_model_name(self.backend, str(m["id"]))}
            for m in self.effective_models()
        ]

    @property
    def configured_models(self) -> tuple[dict[str, Any], ...]:
        """The models a person chose, without the automatic picks."""
        return tuple(m for m in self.models if not m.get("auto"))

    def unserved_families(self, models: Sequence[Mapping[str, Any]]) -> list[str]:
        """The families on the inference API key that *models* offer nothing to.

        Only those can be filled automatically: the server holds no login to list a
        passthrough family's models with.
        """
        return [f for f in self.inference_families if not models_for_family(models, f)]

    def to_response(self) -> dict[str, Any]:
        """The API form; keys appear only masked."""
        effective = self.effective_models()
        return {
            "id": self.id,
            "object": "managed_connection",
            "name": self.name,
            "scope": "shared" if self.shared else "personal",
            "gateway_url": self.gateway_url,
            "backend": self.backend,
            "route": self.route,
            "base_url": self.base_url,
            "models": [dict(m) for m in self.models],
            "model_allowlists": list(self.model_allowlists),
            "effective_models": {
                family: list(models_for_family(effective, family)) for family in self.harnesses
            },
            "harnesses": list(self.harnesses),
            "passthrough_families": list(self.passthrough_families),
            "api_key": self.api_key_masked,
            "passthrough_key": self.passthrough_key_masked,
            "budget_key": self.budget_key_masked,
            "auto_models": dict(self.auto_models) if self.auto_models else None,
            # For API clients from before ``passthrough_families``.
            "auth_mode": self.auth_mode,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class ConnectionSecrets:
    """A connection's plaintext keys; never log or return. A key not stored is empty."""

    connection: ManagedConnection
    api_key: str = field(repr=False)
    budget_key: str | None = field(default=None, repr=False)
    passthrough_key: str = field(default="", repr=False)

    def family_key(self, family: str | None) -> FamilyKey:
        """The key calls for *family* carry: the passthrough key for a passthrough family,
        else the inference API key. Never the other one in its place.

        :param family: The harness family, e.g. ``"claude"``; ``None`` reads as a family
            on the inference API key.
        """
        passthrough = family in self.connection.passthrough_families
        key = self.passthrough_key if passthrough else self.api_key
        missing = PASSTHROUGH_KEY_MISSING if passthrough else CONNECTION_KEY_MISSING
        return FamilyKey(family or "", passthrough, key or None, None if key else missing)


@dataclass(frozen=True)
class FamilyKey:
    """The key one harness family of a connection sends.

    :param family: e.g. ``"codex"``.
    :param passthrough: Whether the family keeps its own login and the key only names
        the person.
    :param key: The plaintext key, or ``None`` when *problem* says why there is none.
    :param problem: A credential reply ``problem``, e.g. ``"passthrough_key_missing"``.
    """

    family: str
    passthrough: bool
    key: str | None = field(repr=False)
    problem: str | None = None


def _text(body: Mapping[str, Any], key: str, *, limit: int) -> str:
    value = body.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ManagedConnectionError(
            f"{key} must be a non-empty string of at most {limit} characters"
        )
    return value.strip()


#: Prefix of a Claude.ai subscription OAuth token, which Omnigent never stores.
_CLAUDE_OAUTH_PREFIX = "sk-ant-oat"


def _secret(body: Mapping[str, Any], key: str) -> str:
    value = body.get(key)
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _MAX_KEY
        or any(c.isspace() or ord(c) < 32 for c in value)
    ):
        raise ManagedConnectionError(f"{key} must be a single-line string without spaces")
    if value.startswith(_CLAUDE_OAUTH_PREFIX):
        raise ManagedConnectionError(
            f"{key} must not be a Claude.ai OAuth token; use a passthrough key "
            "so Claude Code keeps its own login"
        )
    return value


def gateway_origin(url: str) -> tuple[str, str, int | None]:
    """The scheme, host and port a gateway URL sends its keys to.

    :param url: A gateway URL, e.g. ``"https://Gateway.example.com:443/v1"``.
    :returns: e.g. ``("https", "gateway.example.com", 443)``; a URL without a
        port has its scheme's default port.
    :raises ValueError: When the URL has control characters, or a port that is
        not plain ASCII digits in range: the HTTP client could read it differently.
    """
    if any(ord(char) <= 32 or ord(char) == 127 or char == "\\" for char in url):
        raise ValueError("gateway URL has control characters, spaces or a backslash")
    parts = urlsplit(url)
    host = parts.hostname or ""
    if "%" in host:
        raise ValueError("gateway URL host has an escape")
    hostport = parts.netloc.rpartition("@")[2]
    port: int | None = None
    raw_port: str | None
    if hostport.startswith("["):
        # The colons of a bracketed IPv6 host are not a port separator.
        tail = hostport.partition("]")[2]
        if tail and not tail.startswith(":"):
            raise ValueError("gateway URL host is malformed")
        raw_port = tail[1:] if tail else None
    elif ":" in hostport:
        raw_port = hostport.partition(":")[2]
    else:
        raw_port = None
    if raw_port is not None:
        if not (raw_port.isascii() and raw_port.isdigit()) or not 0 < int(raw_port) < 65536:
            raise ValueError("gateway URL port must be plain digits in range")
        port = int(raw_port)
    if port is None:
        port = {"https": 443, "http": 80}.get(parts.scheme.lower())
    return parts.scheme.lower(), host.lower(), port


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _same_gateway(new_url: str, stored_url: str) -> bool:
    """Whether both URLs name one origin; an unreadable stored URL is a different gateway."""
    try:
        return gateway_origin(new_url) == gateway_origin(stored_url)
    except ValueError:
        return False


def _validate_gateway_url(value: str) -> str:
    try:
        parts = urlsplit(value)
        scheme, host, _ = gateway_origin(value)
    except ValueError as exc:
        raise ManagedConnectionError(f"gateway_url is not a plain URL: {exc}") from exc
    if scheme not in {"http", "https"} or not host:
        raise ManagedConnectionError("gateway_url must be an http(s) URL")
    if scheme == "http" and not _is_loopback(host):
        raise ManagedConnectionError("gateway_url must use https unless it is a loopback address")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ManagedConnectionError(
            "gateway_url must not carry credentials, a query or a fragment"
        )
    return value.rstrip("/")


def _validate_route(value: object) -> str:
    if value in (None, ""):
        return ""
    if (
        not isinstance(value, str)
        or not value.startswith("/")
        or len(value) > 256
        or any(c.isspace() or c in "?#" or ord(c) < 32 for c in value)
    ):
        raise ManagedConnectionError("route must be a path starting with '/', without a query")
    return value.rstrip("/")


def _validate_models(raw: object) -> tuple[dict[str, Any], ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > _MAX_MODELS:
        raise ManagedConnectionError(f"models must be a list of at most {_MAX_MODELS} entries")
    models: list[dict[str, Any]] = []
    for entry in raw:
        if isinstance(entry, str):
            entry = {"id": entry}
        if not isinstance(entry, Mapping):
            raise ManagedConnectionError("each model must be an id string or an object")
        unknown = set(entry) - _MODEL_FIELDS
        if unknown:
            raise ManagedConnectionError(f"Unknown model field {sorted(unknown)[0]!r}")
        model_id = entry.get("id")
        if not isinstance(model_id, str) or not _MODEL_ID.match(model_id):
            raise ManagedConnectionError(
                "each model needs an id (letters, digits and . _ : / @ + -)"
            )
        model: dict[str, Any] = {"id": model_id}
        if "display_name" in entry:
            model["display_name"] = _text(entry, "display_name", limit=128)
        for flag in ("default", "vision"):
            if flag in entry:
                if not isinstance(entry[flag], bool):
                    raise ManagedConnectionError(f"model {flag} must be true or false")
                model[flag] = entry[flag]
        if "wire_api" in entry:
            if entry["wire_api"] not in WIRE_APIS:
                raise ManagedConnectionError(f"wire_api must be one of {list(WIRE_APIS)}")
            model["wire_api"] = entry["wire_api"]
        if "context_window" in entry:
            window = entry["context_window"]
            if isinstance(window, bool) or not isinstance(window, int) or window <= 0:
                raise ManagedConnectionError("context_window must be a positive integer")
            model["context_window"] = window
        if "harnesses" in entry:
            model["harnesses"] = list(_validate_harnesses(entry["harnesses"]))
        if entry.get("auto") is True:
            model["auto"] = True
        models.append(model)
    # Automatic picks are replaced on save, so only a person's defaults can clash.
    chosen = [m for m in models if m.get("default") and not m.get("auto")]
    if sum(1 for m in chosen if "harnesses" not in m) > 1:
        raise ManagedConnectionError("at most one model without harnesses can be the default")
    for family in HARNESS_FAMILIES:
        if sum(1 for m in chosen if family in m.get("harnesses", ())) > 1:
            raise ManagedConnectionError(f"at most one model can be the default for {family}")
    return tuple(models)


def _validate_harnesses(raw: object) -> tuple[str, ...]:
    if raw is None:
        return HARNESS_FAMILIES
    if not isinstance(raw, list) or not raw or any(item not in HARNESS_FAMILIES for item in raw):
        raise ManagedConnectionError(
            f"harnesses must be a non-empty subset of {list(HARNESS_FAMILIES)}"
        )
    return tuple(dict.fromkeys(raw))


def _validate_fields(body: Mapping[str, Any], *, partial: bool) -> dict[str, Any]:
    """Validated non-secret fields; with *partial* only those present."""
    unknown = set(body) - _CREATE_FIELDS
    if unknown:
        raise ManagedConnectionError(f"Unknown connection field {sorted(unknown)[0]!r}")
    fields: dict[str, Any] = {}
    if not partial or "name" in body:
        fields["name"] = _text(body, "name", limit=100)
    if not partial or "gateway_url" in body:
        fields["gateway_url"] = _validate_gateway_url(_text(body, "gateway_url", limit=2048))
    if not partial or "backend" in body:
        backend = body.get("backend", "generic")
        if backend not in BACKENDS:
            raise ManagedConnectionError(f"backend must be one of {list(BACKENDS)}")
        fields["backend"] = backend
    if not partial or "route" in body:
        fields["route"] = _validate_route(body.get("route"))
    if "model_allowlists" in body:
        raw = body["model_allowlists"]
        if not isinstance(raw, list) or any(f not in HARNESS_FAMILIES for f in raw):
            raise ManagedConnectionError("model_allowlists must list harness families")
        fields["model_allowlists"] = tuple(dict.fromkeys(raw))
    if not partial or "models" in body:
        fields["models"] = _validate_models(body.get("models"))
    if not partial or "harnesses" in body:
        fields["harnesses"] = _validate_harnesses(body.get("harnesses"))
    if "passthrough_families" in body:
        fields["passthrough_families"] = _validate_passthrough_families(
            body["passthrough_families"]
        )
    return fields


def _validate_passthrough_families(raw: object) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or any(item not in HARNESS_FAMILIES for item in raw):
        raise ManagedConnectionError(
            f"passthrough_families must be a list with any of {list(PASSTHROUGH_FAMILIES)}"
        )
    return tuple(f for f in HARNESS_FAMILIES if f in raw)


def without_auth_mode(body: Mapping[str, Any]) -> dict[str, Any]:
    """A request body with ``auth_mode`` (clients from before ``passthrough_families``)
    rewritten to the current fields.

    ``subscription_passthrough`` was a Claude-only connection whose ``api_key`` was the
    person's passthrough key; ``virtual_key`` is a connection without passthrough.

    :param body: e.g. ``{"auth_mode": "subscription_passthrough", "api_key": "<key>"}``.
    :returns: e.g. ``{"harnesses": ["claude"], "passthrough_families": ["claude"],
        "passthrough_key": "<key>"}``.
    """
    body = dict(body)
    if "auth_mode" not in body:
        return body
    auth_mode = body.pop("auth_mode")
    if auth_mode not in AUTH_MODES:
        raise ManagedConnectionError(f"auth_mode must be one of {list(AUTH_MODES)}")
    if auth_mode == AUTH_VIRTUAL_KEY:
        body.setdefault("passthrough_families", [])
        return body
    if body.setdefault("harnesses", ["claude"]) != ["claude"]:
        raise ManagedConnectionError(
            'A Claude subscription connection serves Claude only: set harnesses to ["claude"]'
        )
    body.setdefault("passthrough_families", ["claude"])
    if "api_key" in body and "passthrough_key" not in body:
        body["passthrough_key"] = body.pop("api_key")
    return body


def _require_passthrough_fits(
    passthrough: Sequence[str], *, backend: str, shared: bool, harnesses: Sequence[str]
) -> None:
    """Passthrough families are served families, on a personal Archestra connection.

    The passthrough key names one person, and only Archestra reads it from
    ``X-Archestra-Virtual-Key`` next to the harness's own login.
    """
    if not passthrough:
        return
    if shared:
        raise ManagedConnectionError(
            "A shared connection cannot use a passthrough key: the key names one person. "
            "Use a personal connection"
        )
    if backend != PASSTHROUGH_BACKEND:
        raise ManagedConnectionError(
            "A passthrough key needs an Archestra gateway (passthrough virtual key)"
        )
    capable = passthrough_capable_families(backend, shared=shared)
    for family in passthrough:
        if family not in harnesses:
            raise ManagedConnectionError(
                f"passthrough_families names {family}, which is not one of the "
                "connection's harnesses"
            )
        if family not in capable:
            raise ManagedConnectionError(
                f"{FAMILY_LABELS[family]} cannot use a passthrough key on a {backend} gateway"
            )


def _require_copilot_model(
    passthrough: Sequence[str], models: Sequence[Mapping[str, Any]]
) -> None:
    """Copilot on a passthrough key needs a model name the connection lists.

    Copilot CLI and SDK refuse a custom provider without an explicit model, and the
    server cannot list models with the person's own GitHub sign-in, which only the host has.
    """
    if "copilot" in passthrough and not models_for_family(models, "copilot"):
        raise ManagedConnectionError(
            "Copilot on a passthrough key needs a model: add at least one model name for "
            "Copilot under Models. The server cannot list them, because only your host has "
            "your GitHub Copilot sign-in"
        )


def _require_keys(secret: Mapping[str, Any], connection_families: _Families) -> None:
    """Each key some served family sends must be stored."""
    if connection_families.passthrough and not secret.get("passthrough_key"):
        raise ManagedConnectionError(
            "passthrough_key is required: "
            f"{_labels(connection_families.passthrough)} use the passthrough key"
        )
    if connection_families.inference and not secret.get("api_key"):
        raise ManagedConnectionError(
            "api_key is required: "
            f"{_labels(connection_families.inference)} use the inference API key"
        )


def _labels(families: Sequence[str]) -> str:
    return ", ".join(FAMILY_LABELS[f] for f in families)


@dataclass(frozen=True)
class _Families:
    """A connection's served families, split by the key they send."""

    passthrough: tuple[str, ...]
    inference: tuple[str, ...]

    @classmethod
    def of(cls, harnesses: Sequence[str], passthrough: Sequence[str]) -> _Families:
        return cls(
            tuple(f for f in harnesses if f in passthrough),
            tuple(f for f in harnesses if f not in passthrough),
        )


def _stored_keys(
    metadata: Mapping[str, Any], secret: Mapping[str, Any]
) -> tuple[tuple[str, ...], dict[str, Any]]:
    """A stored connection's passthrough families and keys in the current form.

    A connection stored with ``auth_mode: subscription_passthrough`` (before
    ``passthrough_families``) is Claude on passthrough, and its ``api_key`` is the
    passthrough key: it has no inference API key.

    :returns: e.g. ``(("claude",), {"passthrough_key": "<key>"})``.
    """
    harnesses = tuple(metadata.get("harnesses") or HARNESS_FAMILIES)
    secret = dict(secret)
    if "passthrough_families" not in metadata and metadata.get("auth_mode") == AUTH_SUBSCRIPTION:
        if "api_key" in secret:
            secret["passthrough_key"] = secret.pop("api_key")
        return tuple(f for f in harnesses if f == "claude"), secret
    stored = metadata.get("passthrough_families") or ()
    return tuple(f for f in harnesses if f in stored), secret


def _without_unserved_claude(backend: str, raw: Sequence[Any]) -> tuple[dict[str, Any], ...]:
    """Entries as stored, except a model with no ``harnesses`` list that the gateway
    does not serve over Messages is no longer offered to Claude (same rule as discovery).

    :param backend: ``generic``, ``litellm`` or ``archestra``.
    :param raw: The stored model entries.
    """
    models: list[dict[str, Any]] = []
    for entry in raw:
        entry = dict(entry)
        if not entry.get("harnesses") and not served_over_messages(backend, str(entry.get("id"))):
            entry["harnesses"] = [f for f in model_families(entry) if f != "claude"]
        models.append(entry)
    return tuple(models)


def _owner_key(user_id: str | None) -> str:
    return user_id or LOCAL_OWNER


class ManagedConnections:
    """Server-managed connections over the encrypted credential store.

    :param store: The credential store; its cipher encrypts the keys.
    """

    def __init__(self, store: CredentialStore) -> None:
        from omnigent.gateway_discovery import GatewayPolicy

        #: The raw store, for tests that write rows as an older release stored them.
        self._store = store
        self._rows = ManagedConnectionStore(store)
        #: Set by the app; lets the broker check a session's project binds a connection.
        self.project_store: Any | None = None
        #: Set by the app; the conversation store, to find a session's host and project.
        self.session_store: Any | None = None
        #: Set by the app from the ``connection_attribution_headers`` release feature.
        self.attribution_headers_enabled: bool = False
        #: Set by the app from the server config: the gateways the server may call.
        self.gateway_policy: GatewayPolicy = GatewayPolicy()
        #: Tests inject a fake gateway here.
        self.gateway_transport: httpx.BaseTransport | None = None
        self._auto_lock = threading.Lock()
        self._auto_attempts: dict[str, float] = {}

    def session_binding(
        self, connection_id: str, *, session_id: str, host_id: str, user_id: str | None
    ) -> ProjectConnection | None:
        """The binding of *connection_id* by *session_id*'s own project, or ``None``.

        Found only when the session runs on *host_id*, is owned by *user_id*, and
        its project (not another project of the owner) binds the connection for
        the session's own harness family, the one its routing label names, and
        the connection, visible to the owner, still serves that family. An unfiled
        child inherits its direct parent's project only on the same host and owner.
        """
        if self.project_store is None or self.session_store is None:
            return None
        from omnigent.project_connections import (
            PROJECT_CONNECTION_LABEL_KEY,
            connections_from_config,
            split_routing_label,
        )

        conversation = self.session_store.get_conversation(session_id)
        if conversation is None or conversation.host_id != host_id:
            return None
        if self.session_store.get_session_owner(session_id, owner_only=True) != user_id:
            return None
        project_id = conversation.project_id
        if project_id is None and (parent_id := conversation.parent_conversation_id):
            parent = self.session_store.get_conversation(parent_id)
            if parent is None or parent.host_id != host_id:
                return None
            if self.session_store.get_session_owner(parent_id, owner_only=True) != user_id:
                return None
            project_id = parent.project_id
        if not project_id:
            return None
        project = self.project_store.get(project_id, user_id=user_id)
        if project is None:
            return None
        family, _ = split_routing_label(conversation.labels.get(PROJECT_CONNECTION_LABEL_KEY))
        binding = connections_from_config(project.config).get(family or "")
        if binding is None or binding.connection_id != connection_id:
            return None
        # The binding rules still hold: the owner sees the connection and it serves the family.
        visible = self.get(connection_id, user_id=user_id)
        return binding if visible is not None and family in visible.harnesses else None

    def session_family(self, session_id: str) -> str | None:
        """The harness family *session_id* is routed for, from its routing label."""
        if self.session_store is None:
            return None
        from omnigent.project_connections import PROJECT_CONNECTION_LABEL_KEY, split_routing_label

        conversation = self.session_store.get_conversation(session_id)
        if conversation is None:
            return None
        return split_routing_label(conversation.labels.get(PROJECT_CONNECTION_LABEL_KEY))[0]

    def _entity(
        self,
        connection_id: str,
        owner: str,
        metadata: Mapping[str, Any],
        secret: Mapping[str, Any] | None,
        created_at: int | None,
        updated_at: int | None,
    ) -> ManagedConnection:
        shared = owner == SHARED_OWNER
        backend = str(metadata.get("backend", "generic"))
        passthrough, secret = _stored_keys(metadata, secret or {})
        return ManagedConnection(
            id=connection_id,
            name=str(metadata.get("name", "")),
            shared=shared,
            owner=None if shared else owner,
            gateway_url=str(metadata.get("gateway_url", "")),
            backend=backend,
            route=str(metadata.get("route", "")),
            models=_without_unserved_claude(backend, metadata.get("models") or ()),
            model_allowlists=tuple(metadata.get("model_allowlists", ())),
            catalog=tuple(metadata["catalog"]) if "catalog" in metadata else None,
            harnesses=tuple(metadata.get("harnesses") or HARNESS_FAMILIES),
            passthrough_families=passthrough,
            api_key_masked=mask_secret(secret.get("api_key")),
            passthrough_key_masked=mask_secret(secret.get("passthrough_key")),
            budget_key_masked=mask_secret(secret.get("budget_key")),
            created_at=created_at,
            updated_at=updated_at,
            auto_models=_current_auto_status(
                metadata.get("auto_models"),
                self.gateway_policy,
                str(metadata.get("gateway_url", "")),
            ),
        )

    def _read(
        self, connection_id: str, owner: str, *, with_secret: bool
    ) -> tuple[ManagedConnection, dict[str, Any]] | None:
        """The connection and, with *with_secret*, its keys in the current form."""
        row = self._rows.read(owner, connection_id)
        if row is None:
            return None
        entity = self._entity(
            connection_id, owner, row.metadata, row.secret, row.created_at, row.updated_at
        )
        return entity, _stored_keys(row.metadata, row.secret or {})[1] if with_secret else {}

    def _stored(self, connection_id: str, owner: str) -> ManagedConnection | None:
        """*owner*'s connection as it is stored now."""
        found = self._read(connection_id, owner, with_secret=False)
        return found[0] if found else None

    def _find(
        self, connection_id: str, user_id: str | None, *, with_secret: bool = False
    ) -> tuple[ManagedConnection, dict[str, Any]] | None:
        """The user's own connection, else the shared one, with that id."""
        for owner in (_owner_key(user_id), SHARED_OWNER):
            found = self._read(connection_id, owner, with_secret=with_secret)
            if found is not None:
                return found
        return None

    def get(self, connection_id: str, *, user_id: str | None) -> ManagedConnection | None:
        """A connection visible to *user_id* (personal or shared), or ``None``."""
        found = self._find(connection_id, user_id)
        return found[0] if found else None

    def list(self, *, user_id: str | None) -> list[ManagedConnection]:
        """Connections visible to *user_id*: their own and the shared ones."""
        rows = self._rows.owned_by({_owner_key(user_id), SHARED_OWNER})
        found = [self._read(row.account_id, row.user_id, with_secret=False) for row in rows]
        return sorted(
            (entry[0] for entry in found if entry is not None),
            key=lambda c: (c.name.lower(), c.id),
        )

    def create(
        self, body: Mapping[str, Any], *, user_id: str | None, allow_shared: bool
    ) -> ManagedConnection:
        """Create a connection from a validated request body.

        :param body: ``name``, ``gateway_url`` and optional fields; ``passthrough_key``
            when ``passthrough_families`` names a harness, and ``api_key`` when some
            harness is not among them.
        :param user_id: The creator.
        :param allow_shared: Whether the caller may create a shared connection.
        :raises ManagedConnectionError: On invalid input, or ``shared`` without permission.
        """
        body = without_auth_mode(body)
        fields = _validate_fields(body, partial=False)
        self._require_allowed_gateway(fields["gateway_url"])
        fields["models"] = tuple(m for m in fields["models"] if not m.get("auto"))
        shared = body.get("shared", False)
        if not isinstance(shared, bool):
            raise ManagedConnectionError("shared must be true or false")
        passthrough = fields.setdefault("passthrough_families", ())
        _require_passthrough_fits(
            passthrough, backend=fields["backend"], shared=shared, harnesses=fields["harnesses"]
        )
        secret = {key: _secret(body, key) for key in SECRET_FIELDS if body.get(key) is not None}
        _require_keys(secret, _Families.of(fields["harnesses"], passthrough))
        _require_copilot_model(passthrough, fields["models"])
        if shared and not allow_shared:
            raise ManagedConnectionError(
                "Only server administrators can create shared connections",
                code=ErrorCode.FORBIDDEN,
            )
        owner = SHARED_OWNER if shared else _owner_key(user_id)
        connection_id = uuid.uuid4().hex
        row = self._rows.save(owner, connection_id, keys=secret, metadata=_jsonable(fields))
        return self._entity(
            connection_id, owner, row.metadata, secret, row.created_at, row.updated_at
        )

    def update(
        self,
        connection_id: str,
        body: Mapping[str, Any],
        *,
        user_id: str | None,
        is_admin: bool,
    ) -> ManagedConnection | None:
        """Change fields and keys; an omitted key stays as it is, ``null`` removes it.

        A harness removed from ``harnesses`` leaves ``passthrough_families`` too. A key
        no served family sends stays stored and is never sent.

        :returns: The updated connection, or ``None`` when none is visible.
        :raises ManagedConnectionError: On invalid input, on editing a shared
            connection without being an admin, or when other changes overtook the
            edit twice.
        """
        if "shared" in body:
            raise ManagedConnectionError("The scope of a connection cannot be changed")
        for _attempt in range(2):
            for owner in (_owner_key(user_id), SHARED_OWNER):
                if version := self._rows.version(owner, connection_id):
                    break
            row = self._rows.read(owner, connection_id)
            if row is None:
                return None
            current = self._entity(
                connection_id, owner, row.metadata, row.secret, row.created_at, row.updated_at
            )
            self._require_writable(current, is_admin=is_admin)
            metadata, keys = self._edited(current, row, body)
            updated_at = self._rows.replace(
                owner,
                connection_id,
                metadata,
                version=version,
                keys=None if keys == row.secret else keys,
            )
            if updated_at is not None:
                return self._entity(
                    connection_id, owner, metadata, keys, row.created_at, updated_at
                )
        raise ManagedConnectionError(
            "The connection was changed at the same time; reload it and try again",
            code=ErrorCode.CONFLICT,
        )

    def _edited(
        self, current: ManagedConnection, row: ProviderConnection, body: Mapping[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """The metadata and keys of *row*, read as *current*, after the edit *body*."""
        _, secret = _stored_keys(row.metadata, row.secret or {})
        body = without_auth_mode(body)
        fields = _validate_fields(body, partial=True)
        backend = fields.get("backend", current.backend)
        harnesses = fields.get("harnesses", current.harnesses)
        if "passthrough_families" in fields:
            passthrough = fields["passthrough_families"]
        else:
            passthrough = tuple(f for f in current.passthrough_families if f in harnesses)
        fields["passthrough_families"] = passthrough
        _require_passthrough_fits(
            passthrough, backend=backend, shared=current.shared, harnesses=harnesses
        )
        if "gateway_url" in fields:
            self._require_allowed_gateway(fields["gateway_url"])
        if "models" in fields:
            # A person's selection replaces theirs; automatic picks stay until refilled.
            chosen = tuple(m for m in fields["models"] if not m.get("auto"))
            fields["models"] = chosen + tuple(m for m in current.models if m.get("auto"))
        if "gateway_url" in fields and not _same_gateway(
            fields["gateway_url"], current.gateway_url
        ):
            # The stored keys belong to the old gateway: never send them to a new one.
            for key in SECRET_FIELDS:
                if body.get(key) is None:
                    secret.pop(key, None)
        for key in SECRET_FIELDS:
            if body.get(key) is not None:
                secret[key] = _secret(body, key)
            elif key in body:
                secret.pop(key, None)
        _require_keys(secret, _Families.of(harnesses, passthrough))
        _require_copilot_model(passthrough, fields.get("models", current.models))
        metadata = {**row.metadata, **_jsonable(fields)}
        # ``passthrough_families`` and the keys are now stored in the current form.
        metadata.pop("auth_mode", None)
        if any(k in body for k in SECRET_FIELDS) or any(
            k in fields and fields[k] != getattr(current, k)
            for k in ("backend", "route", "gateway_url", "harnesses", "passthrough_families")
        ):
            metadata.pop("catalog", None)
        return metadata, secret

    def delete(self, connection_id: str, *, user_id: str | None, is_admin: bool) -> bool:
        """Remove a visible connection; ``False`` when none is visible."""
        found = self._find(connection_id, user_id)
        if found is None:
            return False
        self._require_writable(found[0], is_admin=is_admin)
        owner = SHARED_OWNER if found[0].shared else _owner_key(found[0].owner)
        return self._rows.delete(owner, connection_id)

    @staticmethod
    def _require_writable(connection: ManagedConnection, *, is_admin: bool) -> None:
        if connection.shared and not is_admin:
            raise ManagedConnectionError(
                "Only server administrators can change a shared connection",
                code=ErrorCode.FORBIDDEN,
            )

    def secrets(self, connection_id: str, *, user_id: str | None) -> ConnectionSecrets | None:
        """The keys of a connection visible to *user_id*, for the credential broker.

        ``None`` when none is visible or its keys cannot be decrypted. A key that is
        not stored is empty: :meth:`ConnectionSecrets.family_key` says which is missing.
        """
        found = self._find(connection_id, user_id, with_secret=True)
        if found is None:
            return None
        entity, secret = found
        try:
            _validate_gateway_url(entity.gateway_url)
        except ManagedConnectionError as exc:
            raise ManagedConnectionError(f"Update the connection URL: {exc}") from None
        return ConnectionSecrets(
            entity,
            secret.get("api_key") or "",
            secret.get("budget_key"),
            secret.get("passthrough_key") or "",
        )

    def _require_allowed_gateway(self, gateway_url: str) -> None:
        problem = self.gateway_policy.save_problem(gateway_url)
        if problem:
            raise ManagedConnectionError(problem, code=ErrorCode.FORBIDDEN)

    @staticmethod
    def _target(secrets: ConnectionSecrets, api_key: str) -> GatewayTarget:
        """The gateway of the connection, called with *api_key* as the inference key."""
        from omnigent.gateway_discovery import GatewayTarget

        connection = secrets.connection
        return GatewayTarget(
            gateway_url=connection.gateway_url,
            base_url=connection.base_url,
            backend=connection.backend,
            api_key=api_key,
            reporting_key=secrets.budget_key,
            anthropic_base_url=connection.anthropic_base_url,
        )

    def discover(self, connection_id: str, *, user_id: str | None) -> dict[str, Any] | None:
        """List what the connection's gateway serves its harnesses. Read-only.

        The listing uses the inference API key, so it covers the families that send
        it. A passthrough family's models cannot be listed (the server holds no login
        of the person) and no listed model is offered to it.

        :returns: ``{"models", "warnings", "unlisted", "suggested_defaults"}``;
            ``unlisted`` names configured models of the listed families that the gateway
            no longer lists. ``None`` when no connection is visible.
        :raises ManagedConnectionError: When the server may not call the gateway, the
            call fails, or no family uses the inference API key.
        """
        from omnigent.gateway_discovery import GatewayError, discover_models, pick_default

        secrets = self.secrets(connection_id, user_id=user_id)
        if secrets is None:
            return None
        connection = secrets.connection
        families = connection.inference_families
        if not families:
            raise ManagedConnectionError(_NO_DISCOVERY)
        if not secrets.api_key:
            raise ManagedConnectionError("The connection has no inference API key")
        try:
            discovery = discover_models(
                self._target(secrets, secrets.api_key),
                policy=self.gateway_policy,
                transport=self.gateway_transport,
            )
        except GatewayError as exc:
            raise ManagedConnectionError(str(exc)) from None
        self._store_auto_models(
            connection,
            connection.configured_models,
            [m for m in connection.models if m.get("auto")],
            connection.auto_models,
            discovery.models,
        )
        listed = {model.id for model in discovery.models}
        suggested = {
            family: picked.id
            for family in families
            if (picked := pick_default(discovery.models, family)) is not None
        }
        unlisted = [
            m["id"]
            for m in connection.configured_models
            if listed and m["id"] not in listed and set(families).intersection(model_families(m))
        ]
        return {
            "object": "managed_connection.discovery",
            "models": [
                model.to_response([f for f in families if f in model.harnesses])
                for model in discovery.models
            ],
            "warnings": list(discovery.warnings),
            "unlisted": unlisted,
            "suggested_defaults": suggested,
        }

    def run_model_test(
        self, connection_id: str, model: str, api: ModelTestApi, *, user_id: str | None
    ) -> dict[str, Any] | None:
        """Send one fixed prompt to *model* with the inference API key; ``None`` when
        the connection is not visible.

        :raises ManagedConnectionError: When the server may not call the gateway, or
            no family uses the inference API key (passthrough cannot be tested here).
        """
        from omnigent.gateway_discovery import GatewayError, run_model_test

        secrets = self.secrets(connection_id, user_id=user_id)
        if secrets is None:
            return None
        if not secrets.connection.inference_families:
            raise ManagedConnectionError(_NO_TEST)
        if not secrets.api_key:
            raise ManagedConnectionError("The connection has no inference API key")
        try:
            return run_model_test(
                self._target(secrets, secrets.api_key),
                model,
                api,
                policy=self.gateway_policy,
                transport=self.gateway_transport,
            )
        except GatewayError as exc:
            raise ManagedConnectionError(str(exc), code=ErrorCode.FORBIDDEN) from None

    def fill_auto_models(
        self, connection_id: str, *, user_id: str | None
    ) -> ManagedConnection | None:
        """Pick a default model for each harness the configured models leave out.

        Every discovered model that suits such a harness is stored, marked
        ``auto``, with the cheapest suitable one as the harness's default.
        Configured models always win; the automatic list is replaced by the next
        pick (dropping models the gateway no longer lists) or by a configured
        model for that harness.
        A failed discovery, including an unreadable key, keeps the previous picks
        and records why. A session can then run on the harness's default model.

        :returns: The connection as stored afterwards, or ``None`` when none is visible.
        """
        from omnigent.gateway_discovery import GatewayError, discover_models

        connection = self.get(connection_id, user_id=user_id)
        if connection is None:
            return None
        configured = list(connection.configured_models)
        gaps = connection.unserved_families(configured)
        previous = [m for m in connection.models if m.get("auto")]
        status: dict[str, Any] | None = None
        auto: list[dict[str, Any]] = []
        discovered = None
        if connection.inference_families:
            problem = self.gateway_policy.call_problem(connection.gateway_url)
            try:
                secrets = None if problem else self.secrets(connection_id, user_id=user_id)
                if secrets is None or not secrets.api_key:
                    raise GatewayError(problem or "The connection's key cannot be read")
                discovery = discover_models(
                    self._target(secrets, secrets.api_key),
                    policy=self.gateway_policy,
                    transport=self.gateway_transport,
                )
            except (GatewayError, ManagedConnectionError) as exc:
                auto = _kept_auto_models(previous, gaps)
                state = "unavailable" if problem else "failed"
                status = {"status": state, "message": str(exc)}
            else:
                discovered = discovery.models
                auto, trimmed = _auto_models(discovered, gaps, room=_MAX_MODELS - len(configured))
                missing = connection.unserved_families(auto)
                notes = []
                if missing:
                    notes.append("The gateway lists no suitable model for " + ", ".join(missing))
                if trimmed:
                    notes.append(
                        f"{trimmed} suitable models were left out: a connection holds at most "
                        f"{_MAX_MODELS} models"
                    )
                status = {"status": "failed" if missing else "ok", "message": ". ".join(notes)}
                if trimmed:
                    status["trimmed"] = trimmed
            status.update(families=gaps, checked_at=int(time.time()))
        return self._store_auto_models(
            connection, configured, auto, status if gaps else None, discovered
        )

    def _store_auto_models(
        self,
        connection: ManagedConnection,
        configured: Sequence[Mapping[str, Any]],
        auto: Sequence[Mapping[str, Any]],
        status: dict[str, Any] | None,
        discovered: Sequence[Any] | None,
    ) -> ManagedConnection | None:
        owner = SHARED_OWNER if connection.shared else _owner_key(connection.owner)
        version = self._rows.version(owner, connection.id)
        current = self._stored(connection.id, owner)
        if current != connection:
            # Someone saved a selection meanwhile; theirs stands.
            return current
        metadata = self._rows.metadata(owner, connection.id)
        if discovered is not None:
            metadata["catalog"], _ = _auto_models(discovered, connection.inference_families)
        elif (
            metadata.get("models", []) == [*configured, *auto]
            and metadata.get("auto_models") == status
        ):
            return current
        metadata["models"] = [*configured, *auto]
        if status is None:
            metadata.pop("auto_models", None)
        else:
            metadata["auto_models"] = status
        self._rows.replace(owner, connection.id, metadata, version=version)
        # As stored now: a change saved while this one was prepared stands instead.
        return self._stored(connection.id, owner)

    def ensure_auto_models(
        self, connection_id: str, *, user_id: str | None
    ) -> ManagedConnection | None:
        """Retry the automatic pick when a harness of the connection still has no model.

        Explicit retry only, at most once per connection per minute.
        """
        connection = self.get(connection_id, user_id=user_id)
        if (
            connection is None
            or not connection.unserved_families(connection.models)
            or self.gateway_policy.call_problem(connection.gateway_url)
        ):
            return connection
        now = time.monotonic()
        with self._auto_lock:
            last = self._auto_attempts.get(connection_id)
            if last is not None and now - last < _AUTO_RETRY_S:
                return connection
            self._auto_attempts[connection_id] = now
        return self.fill_auto_models(connection_id, user_id=user_id) or connection


def _auto_models(
    models: Sequence[Any], families: Sequence[str], *, room: int | None = None
) -> tuple[list[dict[str, Any]], int]:
    """Every discovered model suited to *families*, marked ``auto``, cheapest as each default.

    ``default`` applies to all of an entry's harnesses, so a model that is one family's
    default and only suits another gets two entries. Defaults come first, then the rest
    in discovery order, up to *room* entries.

    :param models: Discovered models (``DiscoveredModel``), in the gateway's order.
    :param families: The harness families without configured models.
    :param room: How many entries the connection can still hold.
    :returns: The entries and how many suitable entries did not fit.
    """
    from omnigent.gateway_discovery import pick_default

    defaults = {
        family: picked.id
        for family in families
        if (picked := pick_default(models, family)) is not None
    }
    first: list[dict[str, Any]] = []
    rest: list[dict[str, Any]] = []
    for model in models:
        suited = [family for family in families if family in model.harnesses]
        if not suited:
            continue
        details: dict[str, Any] = {"id": model.id}
        if model.display_name:
            details["display_name"] = model.display_name
        if model.wire_api:
            details["wire_api"] = model.wire_api
        if model.context_window:
            details["context_window"] = model.context_window
        if model.vision is not None:
            details["vision"] = model.vision
        default_for = [family for family in suited if defaults.get(family) == model.id]
        others = [family for family in suited if family not in default_for]
        if default_for:
            first.append({**details, "harnesses": default_for, "default": True, "auto": True})
        if others:
            rest.append({**details, "harnesses": others, "auto": True})
    entries = first + rest
    kept = entries if room is None else entries[: max(room, 0)]
    return kept, len(entries) - len(kept)


def _current_auto_status(
    stored: object, policy: GatewayPolicy, gateway_url: str
) -> dict[str, Any] | None:
    """The stored automatic-model status, minus an ``unavailable`` the policy no longer causes.

    ``unavailable`` is stored only when the gateway allow-list refused the call; once the
    operator allows the gateway, the next session or picker load picks models again.
    """
    if not isinstance(stored, Mapping):
        return None
    if stored.get("status") == "unavailable" and not policy.call_problem(gateway_url):
        return None
    return dict(stored)


def _kept_auto_models(
    previous: Sequence[Mapping[str, Any]], families: Sequence[str]
) -> list[dict[str, Any]]:
    """Previous automatic picks, limited to the families that still need one."""
    kept: list[dict[str, Any]] = []
    for model in previous:
        harnesses = [f for f in model.get("harnesses") or () if f in families]
        if harnesses:
            kept.append({**model, "harnesses": harnesses})
    return kept


def build_managed_connections(db_uri: str) -> ManagedConnections | None:
    """The service on the configured credential cipher, or ``None`` when there is none.

    :param db_uri: The server's database URI.
    """
    from omnigent.stores.credential_store.secret_cipher import build_secret_cipher

    cipher = build_secret_cipher()
    return ManagedConnections(CredentialStore(db_uri, cipher)) if cipher is not None else None


def _jsonable(fields: Mapping[str, Any]) -> dict[str, Any]:
    return {k: list(v) if isinstance(v, tuple) else v for k, v in fields.items()}
