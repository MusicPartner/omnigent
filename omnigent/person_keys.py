"""Each person's own gateway keys, per harness family (fork feature).

A person stores up to two kinds of key for a gateway origin
(``scheme://host[:port]``) and a harness family:

- ``passthrough``: an Archestra passthrough virtual key, which "only says who
  you are" and "belongs to one person" (Archestra docs,
  llm-proxy/authentication). A session whose connection runs its harness on own
  login sends it in ``X-Archestra-Virtual-Key``, next to the harness's own login.
- ``personal_chat``: the person's personal virtual chat key. A session whose
  connection runs its harness on personal keys sends it as the inference API
  key, so the gateway uses the providers and subscriptions mapped to it.

A passthrough key stored without a family (the only form before per-harness
keys) applies to every family on own login at that gateway until the person
stores one for that family.

Keys live in the encrypted credential store that holds the connection keys,
under the person's own user id, so no other user and no admin can read or use
them. They are write-only: callers see :func:`mask_secret` output, and
:meth:`PersonKeys.key_for` is the one read of the plaintext, used by the
credential broker for the key owner's own session and by that person's own
model discovery and tests.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from omnigent.gateway_models import (
    ACCESS_CAPABILITIES,
    ACCESS_KEY_KINDS,
    HARNESS_FAMILIES,
    KEY_KIND_PASSTHROUGH,
    KEY_KINDS,
)
from omnigent.managed_connections import (
    COPILOT_OWN_LOGIN,
    LOCAL_OWNER,
    ManagedConnectionError,
    _secret,
    _text,
    _validate_gateway_url,
    gateway_origin_text,
    mask_secret,
)
from omnigent.stores.credential_store.sqlalchemy_store import CredentialStore

#: Credential-store provider key for these rows; the name predates per-harness keys.
STORE_PROVIDER = "archestra_passthrough_keys"
_FIELDS = {"gateway_url", "key", "kind", "family"}


def families_for_kind(kind: str) -> tuple[str, ...]:
    """The harness families some backend lets use a key of *kind*.

    :param kind: ``"passthrough"`` or ``"personal_chat"``.
    """
    modes = {mode for mode, needed in ACCESS_KEY_KINDS.items() if needed == kind}
    return tuple(
        family
        for family in HARNESS_FAMILIES
        if any(modes & set(families.get(family, ())) for families in ACCESS_CAPABILITIES.values())
    )


@dataclass(frozen=True)
class PersonKey:
    """A person's key as shown to that person: no key material.

    :param id: Stable id derived from the gateway origin, kind and family.
    :param gateway_origin: e.g. ``"https://gateway.example.com"``.
    :param kind: ``"passthrough"`` or ``"personal_chat"``.
    :param family: The harness family it is for, e.g. ``"codex"``; ``None`` for a
        passthrough key that applies to every family at the gateway.
    :param key_masked: The masked key, e.g. ``"****abcd"``.
    """

    id: str
    gateway_origin: str
    kind: str
    family: str | None
    key_masked: str | None
    created_at: int | None = None
    updated_at: int | None = None

    def to_response(self) -> dict[str, Any]:
        """The API form; the key appears only masked."""
        return {
            "id": self.id,
            "object": "passthrough_key" if self.kind == KEY_KIND_PASSTHROUGH else "connection_key",
            "gateway_origin": self.gateway_origin,
            "kind": self.kind,
            "family": self.family,
            "key": self.key_masked,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


def person_key_id(origin: str, kind: str = KEY_KIND_PASSTHROUGH, family: str | None = None) -> str:
    """The id of the key stored for *origin*, *kind* and *family*.

    A passthrough key without a family keeps the id it had before per-harness keys.

    :param origin: e.g. ``"https://gateway.example.com"``.
    """
    name = (
        origin
        if kind == KEY_KIND_PASSTHROUGH and family is None
        else f"{origin}\n{kind}\n{family}"
    )
    return hashlib.sha256(name.encode("utf-8")).hexdigest()[:32]


def _validate_kind_and_family(body: Mapping[str, Any]) -> tuple[str, str | None]:
    kind = body.get("kind", KEY_KIND_PASSTHROUGH)
    if kind not in KEY_KINDS:
        raise ManagedConnectionError(f"kind must be one of {list(KEY_KINDS)}")
    family = body.get("family")
    if family is None:
        if kind != KEY_KIND_PASSTHROUGH:
            raise ManagedConnectionError("A personal chat key needs the harness family it is for")
        return kind, None
    allowed = families_for_kind(kind)
    if family == "copilot" and kind == KEY_KIND_PASSTHROUGH:
        raise ManagedConnectionError(COPILOT_OWN_LOGIN)
    if family not in allowed:
        raise ManagedConnectionError(f"family must be one of {list(allowed)}")
    return kind, family


class PersonKeys:
    """Per-person gateway keys over the encrypted credential store.

    :param store: The credential store; its cipher encrypts the keys.
    """

    def __init__(self, store: CredentialStore) -> None:
        self._store = store

    def set(self, body: Mapping[str, Any], *, user_id: str | None) -> PersonKey:
        """Store or replace *user_id*'s key for the origin of ``gateway_url``.

        :param body: ``{"gateway_url": "https://gateway.example.com", "key": "<key>"}``
            plus optional ``kind`` (default ``"passthrough"``) and ``family``; any
            path of the URL is ignored.
        :raises ManagedConnectionError: On an invalid URL, key, kind or family.
        """
        unknown = set(body) - _FIELDS
        if unknown:
            raise ManagedConnectionError(f"Unknown key field {sorted(unknown)[0]!r}")
        origin = gateway_origin_text(_validate_gateway_url(_text(body, "gateway_url", limit=2048)))
        kind, family = _validate_kind_and_family(body)
        secret = {"key": _secret(body, "key")}
        key_id = person_key_id(origin, kind, family)
        metadata: dict[str, Any] = {"gateway_origin": origin, "kind": kind}
        if family is not None:
            metadata["family"] = family
        row = self._store.upsert(
            user_id or LOCAL_OWNER,
            STORE_PROVIDER,
            secret=secret,
            metadata=metadata,
            account_id=key_id,
        )
        return PersonKey(
            key_id,
            origin,
            kind,
            family,
            mask_secret(secret["key"]),
            row.created_at,
            row.updated_at,
        )

    def get(self, key_id: str, *, user_id: str | None) -> PersonKey | None:
        """*user_id*'s own key with that id, masked, or ``None``."""
        row = self._store.get(
            user_id or LOCAL_OWNER, STORE_PROVIDER, account_id=key_id, with_secret=True
        )
        if row is None:
            return None
        family = row.metadata.get("family")
        return PersonKey(
            key_id,
            str(row.metadata.get("gateway_origin", "")),
            # A row stored before per-harness keys names neither: a gateway-wide passthrough key.
            str(row.metadata.get("kind") or KEY_KIND_PASSTHROUGH),
            family if isinstance(family, str) else None,
            mask_secret((row.secret or {}).get("key")),
            row.created_at,
            row.updated_at,
        )

    def list(self, *, user_id: str | None) -> list[PersonKey]:
        """*user_id*'s own keys, masked, by gateway origin, kind and family."""
        owner = user_id or LOCAL_OWNER
        found = [
            self.get(row.account_id, user_id=user_id)
            for row in self._store.list_all(provider=STORE_PROVIDER)
            if row.user_id == owner
        ]
        return sorted(
            (key for key in found if key is not None),
            key=lambda k: (k.gateway_origin, k.kind, k.family or ""),
        )

    def delete(self, key_id: str, *, user_id: str | None) -> PersonKey | None:
        """Remove *user_id*'s own key; the removed entry, or ``None`` when they have none."""
        found = self.get(key_id, user_id=user_id)
        if found is None:
            return None
        self._store.delete(user_id or LOCAL_OWNER, STORE_PROVIDER, account_id=key_id)
        return found

    def _plaintext(self, key_id: str, user_id: str | None) -> str | None:
        row = self._store.get(
            user_id or LOCAL_OWNER, STORE_PROVIDER, account_id=key_id, with_secret=True
        )
        key = (row.secret or {}).get("key") if row is not None else None
        return key if isinstance(key, str) and key else None

    def key_for(
        self,
        gateway_url: str,
        *,
        user_id: str | None,
        kind: str = KEY_KIND_PASSTHROUGH,
        family: str | None = None,
    ) -> str | None:
        """*user_id*'s plaintext key for the origin of *gateway_url*; never log or return.

        The key stored for *family*, else for a passthrough key the one stored for
        every family at the gateway. ``None`` when they stored none, the URL is
        unreadable or the key cannot be decrypted.

        :param kind: ``"passthrough"`` or ``"personal_chat"``.
        :param family: The session's harness family, e.g. ``"claude"``.
        """
        try:
            origin = gateway_origin_text(gateway_url)
        except ValueError:
            return None
        if family is not None:
            specific = self._plaintext(person_key_id(origin, kind, family), user_id)
            if specific is not None:
                return specific
        if kind != KEY_KIND_PASSTHROUGH:
            return None
        return self._plaintext(person_key_id(origin), user_id)
