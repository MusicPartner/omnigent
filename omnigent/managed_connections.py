"""Server-managed connections: gateway access whose key lives on the server.

A connection holds a gateway URL, backend, route, model list and a write-only
``api_key`` (plus an optional ``budget_key`` for reading spend). It is stored in
the encrypted ``connections`` credential store: the secret in ``secret_enc``,
everything else as metadata. A *personal* connection belongs to its creator; a
*shared* connection is created by a server admin and can be bound by any
user's project.

Keys are accepted on create and update and never returned: callers see
:func:`mask_secret` output only. :meth:`ManagedConnections.secrets` is the one
read of the plaintext, used by the credential broker at harness start.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.stores.credential_store.sqlalchemy_store import CredentialStore

#: Credential-store provider key for these rows, and the broker provider segment.
STORE_PROVIDER = "managed_connections"
#: Owner of shared connections; no real account uses it.
SHARED_OWNER = "__omnigent_shared__"
LOCAL_OWNER = "local"

BACKENDS = ("generic", "litellm", "archestra")
HARNESS_FAMILIES = ("claude", "codex", "copilot")
WIRE_APIS = ("chat", "responses")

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
}
_MODEL_FIELDS = {"id", "display_name", "default", "wire_api", "context_window"}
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
    :param route: Optional path appended to the gateway URL.
    :param models: Model entries (``id`` plus optional display and wire fields).
    :param harnesses: Harness families allowed to use it.
    :param api_key_masked: Masked project key.
    :param budget_key_masked: Masked reporting key, or ``None``.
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

    @property
    def base_url(self) -> str:
        """The URL a harness calls: gateway URL plus route."""
        return self.gateway_url.rstrip("/") + self.route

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
            "models": [dict(m) for m in self.models],
            "harnesses": list(self.harnesses),
            "api_key": self.api_key_masked,
            "budget_key": self.budget_key_masked,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class ConnectionSecrets:
    """A connection's plaintext keys; never log or return."""

    connection: ManagedConnection
    api_key: str = field(repr=False)
    budget_key: str | None = field(default=None, repr=False)


def _text(body: Mapping[str, Any], key: str, *, limit: int) -> str:
    value = body.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ManagedConnectionError(
            f"{key} must be a non-empty string of at most {limit} characters"
        )
    return value.strip()


def _secret(body: Mapping[str, Any], key: str) -> str:
    value = body.get(key)
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _MAX_KEY
        or any(c.isspace() or ord(c) < 32 for c in value)
    ):
        raise ManagedConnectionError(f"{key} must be a single-line string without spaces")
    return value


def gateway_origin(url: str) -> tuple[str, str, int | None]:
    """The scheme, host and port a gateway URL sends its keys to.

    :param url: A gateway URL, e.g. ``"https://Gateway.example.com:443/v1"``.
    :returns: e.g. ``("https", "gateway.example.com", 443)``; a URL without a
        port has its scheme's default port.
    """
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        port = None
    if port is None:
        port = {"https": 443, "http": 80}.get(parts.scheme.lower())
    return parts.scheme.lower(), (parts.hostname or "").lower(), port


def _validate_gateway_url(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ManagedConnectionError("gateway_url must be an http(s) URL")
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
        models.append(model)
    if sum(1 for m in models if m.get("default")) > 1:
        raise ManagedConnectionError("at most one model can be the default")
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
    return fields


def _owner_key(user_id: str | None) -> str:
    return user_id or LOCAL_OWNER


class ManagedConnections:
    """Server-managed connections over the encrypted credential store.

    :param store: The credential store; its cipher encrypts the keys.
    """

    def __init__(self, store: CredentialStore) -> None:
        self._store = store
        #: Set by the app; lets the broker check a session's project binds a connection.
        self.project_store: Any | None = None
        #: Set by the app; the conversation store, to find a session's host and project.
        self.session_store: Any | None = None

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
        return ManagedConnection(
            id=connection_id,
            name=str(metadata.get("name", "")),
            shared=shared,
            owner=None if shared else owner,
            gateway_url=str(metadata.get("gateway_url", "")),
            backend=str(metadata.get("backend", "generic")),
            route=str(metadata.get("route", "")),
            models=tuple(metadata.get("models") or ()),
            harnesses=tuple(metadata.get("harnesses") or HARNESS_FAMILIES),
            api_key_masked=mask_secret(secret.get("api_key")),
            budget_key_masked=mask_secret(secret.get("budget_key")),
            created_at=created_at,
            updated_at=updated_at,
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
        secret = {"api_key": _secret(body, "api_key")}
        if body.get("budget_key") is not None:
            secret["budget_key"] = _secret(body, "budget_key")
        shared = body.get("shared", False)
        if not isinstance(shared, bool):
            raise ManagedConnectionError("shared must be true or false")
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
        if "gateway_url" in fields and gateway_origin(fields["gateway_url"]) != gateway_origin(
            current.gateway_url
        ):
            # The stored keys belong to the old gateway: never send them to a new one.
            if body.get("api_key") is None:
                raise ManagedConnectionError(
                    "Changing the gateway to another host needs the API key for that gateway"
                )
            if "budget_key" not in body:
                secret.pop("budget_key", None)
        if "api_key" in body:
            secret["api_key"] = _secret(body, "api_key")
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

        ``None`` when none is visible or its keys cannot be decrypted.
        """
        found = self._find(connection_id, user_id, with_secret=True)
        if found is None or not found[1].get("api_key"):
            return None
        entity, secret = found
        return ConnectionSecrets(entity, secret["api_key"], secret.get("budget_key"))


def build_managed_connections(db_uri: str) -> ManagedConnections | None:
    """The service on the configured credential cipher, or ``None`` when there is none.

    :param db_uri: The server's database URI.
    """
    from omnigent.stores.credential_store.secret_cipher import build_secret_cipher

    cipher = build_secret_cipher()
    return ManagedConnections(CredentialStore(db_uri, cipher)) if cipher is not None else None


def _jsonable(fields: Mapping[str, Any]) -> dict[str, Any]:
    return {k: list(v) if isinstance(v, tuple) else v for k, v in fields.items()}
