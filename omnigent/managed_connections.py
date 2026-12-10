"""Server-managed connections: gateway access whose key lives on the server.

A connection holds a gateway URL, backend, route, model list and a write-only
``api_key``, the inference API key used for discovery, tests and every session
(plus an optional ``budget_key``, the reporting API key, used only for model
details and usage, never for inference). It is stored in
the encrypted ``connections`` credential store: the secret in ``secret_enc``,
everything else as metadata. A *personal* connection belongs to its creator; a
*shared* connection is created by a server admin and can be bound by any
user's project.

Each harness family a connection serves has an access mode (``access``), one of
those the capability matrix in :mod:`omnigent.gateway_models` allows for the
backend: the connection's own key, the session owner's own login (their
passthrough key only identifies them) or the session owner's personal chat key
(:mod:`omnigent.person_keys`). ``api_key`` is needed only while a family uses
the connection's key.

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
    ACCESS_CONNECTION_KEY,
    ACCESS_KEY_KINDS,
    ACCESS_MODES,
    ACCESS_OWN_LOGIN,
    ACCESS_PERSONAL_KEY,
    AUTH_MODES,
    AUTH_SUBSCRIPTION,
    AUTH_VIRTUAL_KEY,
    CONNECTION_KEY_MISSING,
    FAMILY_LABELS,
    HARNESS_FAMILIES,
    OWN_LOGIN_FAMILIES,
    PASSTHROUGH_KEY_MISSING,
    PERSONAL_KEY_MISSING,
    allowed_access_modes,
    model_families,
    models_for_family,
    served_over_messages,
)
from omnigent.stores.credential_store.sqlalchemy_store import CredentialStore

if TYPE_CHECKING:
    import httpx

    from omnigent.gateway_discovery import GatewayPolicy, GatewayTarget, ModelTestApi

#: Credential-store provider key for these rows, and the broker provider segment.
STORE_PROVIDER = "managed_connections"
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
    "budget_key",
    "models",
    "harnesses",
    "auth_mode",
    "own_login",
    "access",
}
#: How long a failed automatic model pick waits before a session or picker retries it.
_AUTO_RETRY_S = 60.0

_CREATE_FIELDS = {
    "name",
    "gateway_url",
    "backend",
    "route",
    "models",
    "harnesses",
    "api_key",
    "budget_key",
    "shared",
    "auth_mode",
    "own_login",
    "access",
}
_MODEL_FIELDS = {
    "id",
    "display_name",
    "default",
    "wire_api",
    "context_window",
    "harnesses",
    "auto",
}
_SUBSCRIPTION_NO_DISCOVERY = (
    "A Claude subscription connection has no model list to discover: the gateway forwards your "
    "own Claude login, which the server does not hold. List the Claude model names to offer, "
    "or leave the list empty to use Claude Code's own default."
)
_SUBSCRIPTION_NO_TEST = (
    "A Claude subscription connection cannot be tested from the server: the request needs your "
    "own Claude login, which only your host has. Start a session to check it."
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
_ARCHESTRA_PROFILE_ROUTE = re.compile(
    r"/v1/(?:model-router|anthropic|openai)/"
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
    :param api_key_masked: Masked inference API key; ``None`` when no family uses one.
    :param budget_key_masked: Masked reporting API key, or ``None``.
    :param access: The access mode of each served harness family, e.g.
        ``{"claude": "own_login", "codex": "connection_key"}``.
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
    auth_mode: str = AUTH_VIRTUAL_KEY
    access: Mapping[str, str] = field(default_factory=dict)

    @property
    def subscription(self) -> bool:
        """Whether Claude Code keeps its own claude.ai login and the key only names the person."""
        return self.auth_mode == AUTH_SUBSCRIPTION

    def access_for(self, family: str) -> str:
        """The access mode of *family*, e.g. ``"personal_key"``; the connection key by default."""
        return self.access.get(family, ACCESS_CONNECTION_KEY)

    @property
    def own_login(self) -> tuple[str, ...]:
        """Families on own login that use each person's own passthrough key.

        Empty for a stored subscription connection, whose own key is its owner's
        passthrough key.
        """
        if self.subscription:
            return ()
        return tuple(f for f in self.harnesses if self.access_for(f) == ACCESS_OWN_LOGIN)

    @property
    def connection_key_families(self) -> tuple[str, ...]:
        """The served families whose sessions send the connection's inference API key."""
        if self.subscription:
            return ()
        return tuple(f for f in self.harnesses if self.access_for(f) == ACCESS_CONNECTION_KEY)

    @property
    def needs_api_key(self) -> bool:
        """Whether a session can ask for the connection's own key."""
        return self.subscription or bool(self.connection_key_families)

    @property
    def gateway_origin(self) -> str:
        """The origin a person's passthrough key is stored for; see :func:`gateway_origin_text`."""
        try:
            return gateway_origin_text(self.gateway_url)
        except ValueError:
            return ""

    @property
    def openai_base_url(self) -> str:
        """The base URL Codex calls on its own login; see :func:`openai_base_url`."""
        return openai_base_url(self.backend, self.gateway_url, self.route)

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
            for m in self.models
        ]

    @property
    def configured_models(self) -> tuple[dict[str, Any], ...]:
        """The models a person chose, without the automatic picks."""
        return tuple(m for m in self.models if not m.get("auto"))

    def unserved_families(self, models: Sequence[Mapping[str, Any]]) -> list[str]:
        """The families on the connection's key that *models* offer nothing to.

        Only those can be filled automatically: the server holds no login for a family on
        own login, and one person's key must not choose the models of a shared connection.
        """
        return [f for f in self.connection_key_families if not models_for_family(models, f)]

    def to_response(self) -> dict[str, Any]:
        """The API form; keys appear only masked."""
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
            "harnesses": list(self.harnesses),
            "api_key": self.api_key_masked,
            # What ``api_key`` is: a stored subscription connection holds its owner's
            # passthrough key there.
            "api_key_kind": "passthrough" if self.subscription else "inference",
            "budget_key": self.budget_key_masked,
            "auto_models": dict(self.auto_models) if self.auto_models else None,
            "auth_mode": self.auth_mode,
            "access": {family: self.access_for(family) for family in self.harnesses},
            "own_login": list(self.own_login),
            "gateway_origin": self.gateway_origin,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class ConnectionSecrets:
    """A connection's plaintext keys; never log or return.

    ``api_key`` is empty for a connection none of whose families uses its own key.
    """

    connection: ManagedConnection
    api_key: str = field(repr=False)
    budget_key: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class FamilyKey:
    """The key one person's calls for one harness family of a connection carry.

    :param family: e.g. ``"codex"``.
    :param access: The family's access mode, e.g. ``"personal_key"``.
    :param key: The plaintext key, or ``None`` when *problem* says why there is none.
    :param source: ``"connection"`` (the connection's key) or ``"personal"`` (the
        person's own key).
    :param problem: A credential reply ``problem``, e.g. ``"personal_key_missing"``.
    """

    family: str
    access: str
    key: str | None = field(repr=False)
    source: str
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
            f"{key} must not be a Claude.ai OAuth token; use subscription passthrough "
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


def gateway_origin_text(url: str) -> str:
    """A gateway URL's origin as text: ``scheme://host[:port]``, without a default port.

    :param url: e.g. ``"https://Gateway.example.com:443/v1/model-router"``.
    :returns: e.g. ``"https://gateway.example.com"``.
    :raises ValueError: As :func:`gateway_origin`.
    """
    scheme, host, port = gateway_origin(url)
    default = {"https": 443, "http": 80}.get(scheme)
    if ":" in host:
        host = f"[{host}]"
    return f"{scheme}://{host}" + ("" if port in (None, default) else f":{port}")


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
        if "default" in entry:
            if not isinstance(entry["default"], bool):
                raise ManagedConnectionError("model default must be true or false")
            model["default"] = entry["default"]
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
    if not partial or "models" in body:
        fields["models"] = _validate_models(body.get("models"))
    if not partial or "harnesses" in body:
        fields["harnesses"] = _validate_harnesses(body.get("harnesses"))
    if "auth_mode" in body:
        if body["auth_mode"] not in AUTH_MODES:
            raise ManagedConnectionError(f"auth_mode must be one of {list(AUTH_MODES)}")
        fields["auth_mode"] = body["auth_mode"]
    if "own_login" in body:
        fields["own_login"] = _validate_own_login(body["own_login"])
    if "access" in body:
        fields["access"] = _validate_access(body["access"])
    return fields


COPILOT_OWN_LOGIN = (
    "Copilot cannot use own login through a gateway: a custom provider replaces GitHub "
    "Copilot's model routing, and the Copilot sign-in cannot be forwarded to it. "
    "Copilot uses the connection's key or each person's personal chat key."
)
_SUBSCRIPTION_ACCESS = {"claude": ACCESS_OWN_LOGIN}


def _validate_own_login(raw: object) -> tuple[str, ...]:
    """The pre-``access`` form: the families on own login, as a list."""
    if raw is None:
        return ()
    if (
        not isinstance(raw, list)
        or any(not isinstance(item, str) for item in raw)
        or any(item not in HARNESS_FAMILIES for item in raw)
    ):
        raise ManagedConnectionError(
            f"own_login must be a list with any of {list(OWN_LOGIN_FAMILIES)}"
        )
    return tuple(dict.fromkeys(raw))


def _validate_access(raw: object) -> dict[str, str]:
    """``access`` as sent: each named family's mode; one left out uses the connection's key."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping) or any(
        family not in HARNESS_FAMILIES or mode not in ACCESS_MODES for family, mode in raw.items()
    ):
        raise ManagedConnectionError(
            f"access must map any of {list(HARNESS_FAMILIES)} to one of {list(ACCESS_MODES)}"
        )
    return dict(raw)


def _stored_access(metadata: Mapping[str, Any]) -> dict[str, str]:
    """The personal access modes a stored connection names; ``own_login`` is the older form."""
    stored = metadata.get("access")
    if isinstance(stored, Mapping):
        return {
            str(family): str(mode)
            for family, mode in stored.items()
            if mode in ACCESS_MODES and mode != ACCESS_CONNECTION_KEY
        }
    return dict.fromkeys(metadata.get("own_login") or (), ACCESS_OWN_LOGIN)


def _requested_access(fields: Mapping[str, Any], current: Mapping[str, str]) -> dict[str, str]:
    """The personal access modes after a create or update names ``access`` or ``own_login``.

    ``access`` replaces the whole mapping. ``own_login`` (clients from before ``access``)
    replaces only the own-login families and keeps the personal-key ones.

    :param fields: The validated request fields.
    :param current: The stored personal modes, e.g. ``{"claude": "own_login"}``.
    """
    if "access" in fields:
        access = {f: m for f, m in fields["access"].items() if m != ACCESS_CONNECTION_KEY}
        named = {f for f, m in access.items() if m == ACCESS_OWN_LOGIN}
        if "own_login" in fields and set(fields["own_login"]) != named:
            raise ManagedConnectionError("access and own_login disagree: send only access")
        return access
    if "own_login" in fields:
        kept = {f: m for f, m in current.items() if m == ACCESS_PERSONAL_KEY}
        return {**kept, **dict.fromkeys(fields["own_login"], ACCESS_OWN_LOGIN)}
    return dict(current)


def _require_access_fits(
    access: Mapping[str, str], *, backend: str, auth_mode: str, harnesses: Sequence[str]
) -> None:
    """Each personal mode must be one the capability matrix allows for a served family.

    A connection whose key is itself one person's passthrough key
    (``subscription_passthrough``) has no per-person keys to choose from.
    """
    if not access:
        return
    if auth_mode == AUTH_SUBSCRIPTION:
        raise ManagedConnectionError(
            "A Claude subscription connection already runs on its owner's login: use either "
            "auth_mode subscription_passthrough or access, not both"
        )
    for family, mode in access.items():
        if family not in harnesses:
            raise ManagedConnectionError(
                f"access names {family}, which is not one of the connection's harnesses"
            )
        allowed = allowed_access_modes(backend, family)
        if mode in allowed:
            continue
        if mode == ACCESS_OWN_LOGIN and family == "copilot":
            raise ManagedConnectionError(COPILOT_OWN_LOGIN)
        if mode == ACCESS_OWN_LOGIN:
            raise ManagedConnectionError(
                "Own login needs an Archestra gateway (each person's passthrough virtual key)"
            )
        raise ManagedConnectionError(
            f"{FAMILY_LABELS[family]} cannot use {mode} on a {backend} gateway; "
            f"it allows {list(allowed)}"
        )


def _require_auth_mode_fits(
    auth_mode: str, *, backend: str, shared: bool, harnesses: Sequence[str]
) -> None:
    """A subscription connection is a person's own, on Archestra, for Claude only.

    The passthrough key belongs to one person, only Archestra reads it from
    ``X-Archestra-Virtual-Key``, and Codex and Copilot send the key itself as
    their bearer, which a passthrough key cannot serve.
    """
    if auth_mode != AUTH_SUBSCRIPTION:
        return
    if shared:
        raise ManagedConnectionError(
            "A Claude subscription connection is personal: its key belongs to one person"
        )
    if backend != "archestra":
        raise ManagedConnectionError(
            "A Claude subscription connection needs an Archestra gateway (passthrough virtual key)"
        )
    if tuple(harnesses) != ("claude",):
        raise ManagedConnectionError(
            'A Claude subscription connection serves Claude only: set harnesses to ["claude"]'
        )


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


@dataclass
class _ModelSource:
    """Which key lists or tests one family's models for the person asking, or why none can.

    :param status: ``"ok"``, ``"own_login"`` (the server holds no login to list with),
        ``"key_missing"`` or ``"failed"`` (the gateway call failed).
    :param key_source: ``"connection"`` or ``"personal"``; ``None`` when no key is used.
    """

    family: str
    access: str
    key: str | None = field(repr=False)
    key_source: str | None
    status: str
    message: str
    origin: str

    @property
    def _label(self) -> str:
        return FAMILY_LABELS.get(self.family, "This connection")

    def fail(self, reason: str) -> None:
        """Record that the gateway call with this source's key failed."""
        self.status, self.message = "failed", reason

    def test_problem(self) -> str:
        """Why a model test cannot run for this family."""
        if self.status == "own_login":
            return (
                f"{self._label} runs on each person's own login, which only their host has: it "
                "cannot be tested from the server. Start a session to check it."
            )
        if self.key_source == "personal":
            return (
                f"{self._label} uses each person's personal chat key and you have none for "
                f"{self.origin}: add yours under Settings > Connections > Your keys to test it."
            )
        return (
            "This connection has no inference API key to test with: choose the harness to "
            "test, which uses your own key."
        )

    def to_response(self) -> dict[str, Any]:
        """The API form; never the key."""
        return {
            "family": self.family,
            "access": self.access,
            "key": self.key_source,
            "status": self.status,
            "message": self.message,
        }


def _model_source(connection: ManagedConnection, found: FamilyKey) -> _ModelSource:
    """How *found*'s family gets its model list: the key to call with, or the reason for none."""
    label = FAMILY_LABELS.get(found.family, "This connection")
    origin = connection.gateway_origin

    def source(key: str | None, key_source: str | None, status: str, message: str) -> _ModelSource:
        return _ModelSource(found.family, found.access, key, key_source, status, message, origin)

    if found.access == ACCESS_OWN_LOGIN:
        return source(
            None,
            None,
            "own_login",
            f"{label} runs on each person's own login, which the server does not hold, so its "
            f"models cannot be listed. Add model names by hand, or leave {label} without "
            "models to use its own default.",
        )
    if found.key is None and found.source == "personal":
        return source(
            None,
            "personal",
            "key_missing",
            f"{label} uses each person's personal chat key and you have none for {origin}. "
            "Add yours under Settings > Connections > Your keys to list its models, or add "
            "model names by hand.",
        )
    if found.key is None:
        return source(
            None, "connection", "key_missing", "The connection has no inference API key."
        )
    if found.source == "personal":
        return source(
            found.key, "personal", "ok", f"Listed with your personal chat key for {label}."
        )
    return source(found.key, "connection", "ok", "Listed with the connection's inference API key.")


def _personal_modes(access: Mapping[str, str]) -> dict[str, str]:
    """The entries of *access* that are not the connection's key."""
    return {f: m for f, m in access.items() if m != ACCESS_CONNECTION_KEY}


def _access_to_store(
    fields: Mapping[str, Any], current: Mapping[str, str], auth_mode: str
) -> dict[str, str]:
    """The personal access modes a create or update stores.

    A subscription connection reports Claude on own login; a client that sends that
    back unchanged asks for nothing new.
    """
    access = _requested_access(fields, current)
    if (
        auth_mode == AUTH_SUBSCRIPTION
        and "own_login" not in fields
        and access == _SUBSCRIPTION_ACCESS
    ):
        return {}
    return access


def _access_metadata(access: Mapping[str, str]) -> dict[str, Any]:
    """*access* as stored: the mapping, plus ``own_login`` for a server from before ``access``."""
    ordered = {f: access[f] for f in HARNESS_FAMILIES if f in access}
    return {
        "access": ordered,
        "own_login": [f for f, mode in ordered.items() if mode == ACCESS_OWN_LOGIN],
    }


def _needs_api_key(access: Mapping[str, str], auth_mode: str, harnesses: Sequence[str]) -> bool:
    """Whether some served family's sessions send the connection's own key."""
    return auth_mode == AUTH_SUBSCRIPTION or any(family not in access for family in harnesses)


def _owner_key(user_id: str | None) -> str:
    return user_id or LOCAL_OWNER


class ManagedConnections:
    """Server-managed connections over the encrypted credential store.

    :param store: The credential store; its cipher encrypts the keys.
    """

    def __init__(self, store: CredentialStore) -> None:
        from omnigent.gateway_discovery import GatewayPolicy
        from omnigent.person_keys import PersonKeys

        self._store = store
        #: Each person's own passthrough and personal chat keys, in the same encrypted store.
        self.person_keys = PersonKeys(store)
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

    def session_binds(
        self, connection_id: str, *, session_id: str, host_id: str, user_id: str | None
    ) -> bool:
        """Whether *session_id*'s own project binds *connection_id*.

        True only when the session runs on *host_id*, is owned by *user_id*, and
        its project (not another project of the owner) binds the connection for
        the session's own harness family, the one its routing label names, and
        the connection, visible to the owner, still serves that family. A session
        with no project or no routing label binds nothing.
        """
        if self.project_store is None or self.session_store is None:
            return False
        from omnigent.project_connections import (
            PROJECT_CONNECTION_LABEL_KEY,
            connections_from_config,
            split_routing_label,
        )

        conversation = self.session_store.get_conversation(session_id)
        if conversation is None or conversation.host_id != host_id or not conversation.project_id:
            return False
        if self.session_store.get_session_owner(session_id, owner_only=True) != user_id:
            return False
        project = self.project_store.get(conversation.project_id, user_id=user_id)
        if project is None:
            return False
        family, _ = split_routing_label(conversation.labels.get(PROJECT_CONNECTION_LABEL_KEY))
        binding = connections_from_config(project.config).get(family or "")
        if binding is None or binding.connection_id != connection_id:
            return False
        # The binding rules still hold: the owner sees the connection and it serves the family.
        visible = self.get(connection_id, user_id=user_id)
        return visible is not None and family in visible.harnesses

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
        secret = secret or {}
        backend = str(metadata.get("backend", "generic"))
        auth_mode = str(metadata.get("auth_mode") or AUTH_VIRTUAL_KEY)
        harnesses = tuple(metadata.get("harnesses") or HARNESS_FAMILIES)
        # A stored subscription connection is Claude on own login with its owner's key on it.
        personal = (
            _SUBSCRIPTION_ACCESS if auth_mode == AUTH_SUBSCRIPTION else _stored_access(metadata)
        )
        return ManagedConnection(
            id=connection_id,
            name=str(metadata.get("name", "")),
            shared=shared,
            owner=None if shared else owner,
            gateway_url=str(metadata.get("gateway_url", "")),
            backend=backend,
            auth_mode=auth_mode,
            access={f: personal.get(f, ACCESS_CONNECTION_KEY) for f in harnesses},
            route=str(metadata.get("route", "")),
            models=_without_unserved_claude(backend, metadata.get("models") or ()),
            harnesses=harnesses,
            api_key_masked=mask_secret(secret.get("api_key")),
            budget_key_masked=mask_secret(secret.get("budget_key")),
            created_at=created_at,
            updated_at=updated_at,
            auto_models=dict(metadata["auto_models"])
            if isinstance(metadata.get("auto_models"), Mapping)
            else None,
        )

    def _read(
        self, connection_id: str, owner: str, *, with_secret: bool
    ) -> tuple[ManagedConnection, dict[str, Any]] | None:
        row = self._store.get(owner, STORE_PROVIDER, account_id=connection_id, with_secret=True)
        if row is None:
            return None
        secret = dict(row.secret or {})
        entity = self._entity(
            connection_id, owner, row.metadata, secret, row.created_at, row.updated_at
        )
        return entity, secret if with_secret else {}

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
        owners = {_owner_key(user_id), SHARED_OWNER}
        rows = [
            row for row in self._store.list_all(provider=STORE_PROVIDER) if row.user_id in owners
        ]
        found = [self._read(row.account_id, row.user_id, with_secret=False) for row in rows]
        return sorted(
            (entry[0] for entry in found if entry is not None),
            key=lambda c: (c.name.lower(), c.id),
        )

    def create(
        self, body: Mapping[str, Any], *, user_id: str | None, allow_shared: bool
    ) -> ManagedConnection:
        """Create a connection from a validated request body.

        :param body: ``name``, ``gateway_url``, ``api_key`` and optional fields.
        :param user_id: The creator.
        :param allow_shared: Whether the caller may create a shared connection.
        :raises ManagedConnectionError: On invalid input, or ``shared`` without permission.
        """
        fields = _validate_fields(body, partial=False)
        self._require_allowed_gateway(fields["gateway_url"])
        fields["models"] = tuple(m for m in fields["models"] if not m.get("auto"))
        shared = body.get("shared", False)
        if not isinstance(shared, bool):
            raise ManagedConnectionError("shared must be true or false")
        auth_mode = fields.get("auth_mode", AUTH_VIRTUAL_KEY)
        if auth_mode == AUTH_SUBSCRIPTION and "harnesses" not in body:
            fields["harnesses"] = ("claude",)
        _require_auth_mode_fits(
            auth_mode, backend=fields["backend"], shared=shared, harnesses=fields["harnesses"]
        )
        access = _access_to_store(fields, {}, auth_mode)
        _require_access_fits(
            access, backend=fields["backend"], auth_mode=auth_mode, harnesses=fields["harnesses"]
        )
        fields.update(_access_metadata(access))
        secret: dict[str, Any] = {}
        # The connection's own key is needed only while a family's sessions send it.
        if body.get("api_key") is not None or _needs_api_key(
            access, auth_mode, fields["harnesses"]
        ):
            secret["api_key"] = _secret(body, "api_key")
        if body.get("budget_key") is not None:
            secret["budget_key"] = _secret(body, "budget_key")
        if shared and not allow_shared:
            raise ManagedConnectionError(
                "Only server administrators can create shared connections",
                code=ErrorCode.FORBIDDEN,
            )
        owner = SHARED_OWNER if shared else _owner_key(user_id)
        connection_id = uuid.uuid4().hex
        row = self._store.upsert(
            owner,
            STORE_PROVIDER,
            secret=secret,
            metadata=_jsonable(fields),
            account_id=connection_id,
        )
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
        """Change fields and keys; omitted keys stay as they are.

        :returns: The updated connection, or ``None`` when none is visible.
        :raises ManagedConnectionError: On invalid input, or editing a shared
            connection without being an admin.
        """
        if "shared" in body:
            raise ManagedConnectionError("The scope of a connection cannot be changed")
        found = self._find(connection_id, user_id, with_secret=True)
        if found is None:
            return None
        current, secret = found
        self._require_writable(current, is_admin=is_admin)
        fields = _validate_fields(body, partial=True)
        auth_mode = fields.get("auth_mode", current.auth_mode)
        if fields.get("auth_mode") == AUTH_SUBSCRIPTION and "harnesses" not in body:
            fields["harnesses"] = ("claude",)
        backend = fields.get("backend", current.backend)
        harnesses = fields.get("harnesses", current.harnesses)
        _require_auth_mode_fits(
            auth_mode, backend=backend, shared=current.shared, harnesses=harnesses
        )
        stored = {} if current.subscription else _personal_modes(current.access)
        access = _access_to_store(fields, stored, auth_mode)
        _require_access_fits(access, backend=backend, auth_mode=auth_mode, harnesses=harnesses)
        fields.update(_access_metadata(access))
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
            if body.get("api_key") is None:
                if _needs_api_key(access, auth_mode, harnesses):
                    raise ManagedConnectionError(
                        "Changing the gateway to another host needs the inference API key "
                        "for that gateway"
                    )
                secret.pop("api_key", None)
            if "budget_key" not in body:
                secret.pop("budget_key", None)
        if body.get("api_key") is not None:
            secret["api_key"] = _secret(body, "api_key")
        elif "api_key" in body:
            # ``api_key: null`` removes a key no family uses any more.
            secret.pop("api_key", None)
        if not secret.get("api_key") and _needs_api_key(access, auth_mode, harnesses):
            users = ", ".join(
                FAMILY_LABELS[f]
                for f in harnesses
                if access.get(f) in (None, ACCESS_CONNECTION_KEY)
            )
            raise ManagedConnectionError(
                f"The connection needs an inference API key: {users} use the connection's key"
            )
        if "budget_key" in body:
            if body["budget_key"] is None:
                secret.pop("budget_key", None)
            else:
                secret["budget_key"] = _secret(body, "budget_key")
        owner = SHARED_OWNER if current.shared else _owner_key(current.owner)
        row = self._store.get(owner, STORE_PROVIDER, account_id=connection_id)
        metadata = {**(row.metadata if row else {}), **_jsonable(fields)}
        saved = self._store.upsert(
            owner, STORE_PROVIDER, secret=secret, metadata=metadata, account_id=connection_id
        )
        return self._entity(
            connection_id, owner, saved.metadata, secret, saved.created_at, saved.updated_at
        )

    def delete(self, connection_id: str, *, user_id: str | None, is_admin: bool) -> bool:
        """Remove a visible connection; ``False`` when none is visible."""
        found = self._find(connection_id, user_id)
        if found is None:
            return False
        self._require_writable(found[0], is_admin=is_admin)
        owner = SHARED_OWNER if found[0].shared else _owner_key(found[0].owner)
        return self._store.delete(owner, STORE_PROVIDER, account_id=connection_id)

    @staticmethod
    def _require_writable(connection: ManagedConnection, *, is_admin: bool) -> None:
        if connection.shared and not is_admin:
            raise ManagedConnectionError(
                "Only server administrators can change a shared connection",
                code=ErrorCode.FORBIDDEN,
            )

    def secrets(self, connection_id: str, *, user_id: str | None) -> ConnectionSecrets | None:
        """The keys of a connection visible to *user_id*, for the credential broker.

        ``None`` when none is visible or its keys cannot be decrypted. ``api_key`` is
        empty for a connection none of whose families uses its own key.
        """
        found = self._find(connection_id, user_id, with_secret=True)
        if found is None:
            return None
        entity, secret = found
        if entity.needs_api_key and not secret.get("api_key"):
            return None
        return ConnectionSecrets(entity, secret.get("api_key") or "", secret.get("budget_key"))

    def family_key(
        self, secrets: ConnectionSecrets, family: str | None, *, user_id: str | None
    ) -> FamilyKey:
        """The key *user_id*'s calls for *family* carry, by the family's access mode.

        The connection's key for a family on it (and for a stored subscription
        connection, whose key is its owner's passthrough key); otherwise *user_id*'s
        own key of the kind the mode needs, never the connection's or another person's.

        :param secrets: The connection's keys, from :meth:`secrets`.
        :param family: The harness family, e.g. ``"claude"``; ``None`` reads as a
            family on the connection's key.
        :param user_id: The session owner, or the person discovering or testing.
        """
        connection = secrets.connection
        mode = connection.access_for(family) if family else ACCESS_CONNECTION_KEY
        if connection.subscription or mode == ACCESS_CONNECTION_KEY:
            return FamilyKey(
                family or "",
                mode,
                secrets.api_key or None,
                "connection",
                None if secrets.api_key else CONNECTION_KEY_MISSING,
            )
        key = self.person_keys.key_for(
            connection.gateway_url, user_id=user_id, kind=ACCESS_KEY_KINDS[mode], family=family
        )
        missing = PASSTHROUGH_KEY_MISSING if mode == ACCESS_OWN_LOGIN else PERSONAL_KEY_MISSING
        return FamilyKey(family or "", mode, key, "personal", None if key else missing)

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
        """List what the connection's gateway serves each harness family. Read-only.

        Each family is listed with the key its sessions would send: the connection's
        key, or *user_id*'s own personal chat key for that family. A family on own
        login, or whose key *user_id* has not stored, is not listed, and a model is
        offered only to the families whose key listed it.

        :returns: ``{"models", "warnings", "unlisted", "suggested_defaults", "sources"}``;
            ``sources`` says per family which key listed its models, or why none did;
            ``unlisted`` names configured models of the listed families that the gateway
            no longer lists. ``None`` when no connection is visible.
        :raises ManagedConnectionError: When the server may not call the gateway or
            every listing fails.
        """
        from omnigent.gateway_discovery import (
            DiscoveredModel,
            GatewayError,
            discover_models,
            pick_default,
        )

        secrets = self.secrets(connection_id, user_id=user_id)
        if secrets is None:
            return None
        connection = secrets.connection
        if connection.subscription:
            raise ManagedConnectionError(_SUBSCRIPTION_NO_DISCOVERY)
        sources = {
            family: _model_source(connection, self.family_key(secrets, family, user_id=user_id))
            for family in connection.harnesses
        }
        # One gateway call per distinct key, however many families share it.
        by_key: dict[str, list[str]] = {}
        for family, source in sources.items():
            if source.key is not None:
                by_key.setdefault(source.key, []).append(family)
        models: dict[str, DiscoveredModel] = {}
        offered: dict[str, list[str]] = {}
        suggested: dict[str, str] = {}
        warnings: list[str] = []
        errors: list[str] = []
        for key, families in by_key.items():
            try:
                discovery = discover_models(
                    self._target(secrets, key),
                    policy=self.gateway_policy,
                    transport=self.gateway_transport,
                )
            except GatewayError as exc:
                errors.append(str(exc))
                for family in families:
                    sources[family].fail(str(exc))
                continue
            warnings.extend(w for w in discovery.warnings if w not in warnings)
            for model in discovery.models:
                models.setdefault(model.id, model)
                suited = [f for f in families if f in model.harnesses]
                offered[model.id] = [*offered.get(model.id, []), *suited]
            for family in families:
                picked = pick_default(discovery.models, family)
                if picked is not None:
                    suggested[family] = picked.id
        if errors and len(errors) == len(by_key):
            raise ManagedConnectionError(errors[0])
        listed_families = {f for f, source in sources.items() if source.status == "ok"}
        unlisted = [
            m["id"]
            for m in connection.configured_models
            if models and m["id"] not in models and listed_families.intersection(model_families(m))
        ]
        return {
            "object": "managed_connection.discovery",
            "models": [models[i].to_response(offered[i]) for i in models],
            "warnings": warnings,
            "unlisted": unlisted,
            "suggested_defaults": suggested,
            "sources": [source.to_response() for source in sources.values()],
        }

    def run_model_test(
        self,
        connection_id: str,
        model: str,
        api: ModelTestApi,
        *,
        user_id: str | None,
        family: str | None = None,
    ) -> dict[str, Any] | None:
        """Send one fixed prompt to *model* through the connection; ``None`` when not visible.

        The call carries the key *family*'s sessions would send: the connection's key, or
        *user_id*'s own personal chat key. Without *family* it is the connection's key.

        :param family: The harness family to test as, e.g. ``"copilot"``.
        :returns: The result, with ``key`` (``"connection"`` or ``"personal"``) and ``family``.
        :raises ManagedConnectionError: When the server may not call the gateway, or
            holds no key to test the family with.
        """
        from omnigent.gateway_discovery import GatewayError, run_model_test

        secrets = self.secrets(connection_id, user_id=user_id)
        if secrets is None:
            return None
        connection = secrets.connection
        if connection.subscription:
            raise ManagedConnectionError(_SUBSCRIPTION_NO_TEST)
        if family is not None and family not in connection.harnesses:
            raise ManagedConnectionError(f"The connection does not serve {family}")
        source = _model_source(connection, self.family_key(secrets, family, user_id=user_id))
        if source.key is None:
            raise ManagedConnectionError(source.test_problem())
        try:
            result = run_model_test(
                self._target(secrets, source.key),
                model,
                api,
                policy=self.gateway_policy,
                transport=self.gateway_transport,
            )
        except GatewayError as exc:
            raise ManagedConnectionError(str(exc), code=ErrorCode.FORBIDDEN) from None
        return {**result, "key": source.key_source, "family": family}

    def fill_auto_models(
        self, connection_id: str, *, user_id: str | None
    ) -> ManagedConnection | None:
        """Pick a default model for each harness the configured models leave out.

        Every discovered model that suits such a harness is stored, marked
        ``auto``, with the cheapest suitable one as the harness's default.
        Configured models always win; the automatic list is replaced by the next
        pick (dropping models the gateway no longer lists) or by a configured
        model for that harness.
        A failed discovery keeps the previous picks and records why, and never
        raises: a session then runs on the harness's default model.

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
        if gaps:
            problem = self.gateway_policy.call_problem(connection.gateway_url)
            secrets = None if problem else self.secrets(connection_id, user_id=user_id)
            try:
                if secrets is None or not secrets.api_key:
                    raise GatewayError(problem or "The connection's key cannot be read")
                # Only the connection's own key picks models every person then runs.
                discovery = discover_models(
                    self._target(secrets, secrets.api_key),
                    policy=self.gateway_policy,
                    transport=self.gateway_transport,
                )
            except GatewayError as exc:
                auto = _kept_auto_models(previous, gaps)
                state = "unavailable" if problem else "failed"
                status = {"status": state, "message": str(exc)}
            else:
                auto, trimmed = _auto_models(
                    discovery.models, gaps, room=_MAX_MODELS - len(configured)
                )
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
        return self._store_auto_models(connection, configured, auto, status)

    def _store_auto_models(
        self,
        connection: ManagedConnection,
        configured: Sequence[Mapping[str, Any]],
        auto: Sequence[Mapping[str, Any]],
        status: dict[str, Any] | None,
    ) -> ManagedConnection | None:
        owner = SHARED_OWNER if connection.shared else _owner_key(connection.owner)
        with self._auto_lock:
            found = self._read(connection.id, owner, with_secret=True)
            if found is None:
                return None
            current, secret = found
            if list(current.configured_models) != list(configured):
                # Someone saved a selection meanwhile; theirs stands.
                return current
            row = self._store.get(owner, STORE_PROVIDER, account_id=connection.id)
            metadata = dict(row.metadata if row else {})
            if (
                metadata.get("models", []) == [*configured, *auto]
                and metadata.get("auto_models") == status
            ):
                return current
            metadata["models"] = [*configured, *auto]
            if status is None:
                metadata.pop("auto_models", None)
            else:
                metadata["auto_models"] = status
            saved = self._store.upsert(
                owner, STORE_PROVIDER, secret=secret, metadata=metadata, account_id=connection.id
            )
        return self._entity(
            connection.id, owner, saved.metadata, secret, saved.created_at, saved.updated_at
        )

    def ensure_auto_models(
        self, connection_id: str, *, user_id: str | None
    ) -> ManagedConnection | None:
        """Retry the automatic pick when a harness of the connection still has no model.

        Called when a session starts or a picker loads, so a gateway that was
        unreachable when the connection was saved is picked up later. At most
        one try per connection per minute; never raises.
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
    models: Sequence[Any], families: Sequence[str], *, room: int = _MAX_MODELS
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
        default_for = [family for family in suited if defaults.get(family) == model.id]
        others = [family for family in suited if family not in default_for]
        if default_for:
            first.append({**details, "harnesses": default_for, "default": True, "auto": True})
        if others:
            rest.append({**details, "harnesses": others, "auto": True})
    entries = first + rest
    kept = entries[: max(room, 0)]
    return kept, len(entries) - len(kept)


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
