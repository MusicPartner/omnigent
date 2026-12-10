"""Each person's own Archestra passthrough keys (fork feature).

A passthrough virtual key "only says who you are" and "belongs to one person"
(Archestra docs, llm-proxy/authentication). A person stores one per Archestra
gateway origin (``scheme://host[:port]``); a session whose connection runs its
harness on own login sends the session owner's key for the connection's
gateway in ``X-Archestra-Virtual-Key``, next to the harness's own login.

Keys live in the encrypted credential store that holds the connection keys,
under the person's own user id, so no other user and no admin can read or use
them. They are write-only: callers see :func:`mask_secret` output, and
:meth:`PassthroughKeys.key_for` is the one read of the plaintext, used by the
credential broker for the key owner's own session.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from omnigent.managed_connections import (
    LOCAL_OWNER,
    ManagedConnectionError,
    _secret,
    _text,
    _validate_gateway_url,
    gateway_origin_text,
    mask_secret,
)
from omnigent.stores.credential_store.sqlalchemy_store import CredentialStore

#: Credential-store provider key for these rows.
STORE_PROVIDER = "archestra_passthrough_keys"
_FIELDS = {"gateway_url", "key"}


@dataclass(frozen=True)
class PassthroughKey:
    """A person's passthrough key as shown to that person: no key material.

    :param id: Stable id derived from the gateway origin.
    :param gateway_origin: e.g. ``"https://gateway.example.com"``.
    :param key_masked: The masked key, e.g. ``"****abcd"``.
    """

    id: str
    gateway_origin: str
    key_masked: str | None
    created_at: int | None = None
    updated_at: int | None = None

    def to_response(self) -> dict[str, Any]:
        """The API form; the key appears only masked."""
        return {
            "id": self.id,
            "object": "passthrough_key",
            "gateway_origin": self.gateway_origin,
            "key": self.key_masked,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


def passthrough_key_id(origin: str) -> str:
    """The id of the key stored for *origin*, e.g. ``"https://gateway.example.com"``."""
    return hashlib.sha256(origin.encode("utf-8")).hexdigest()[:32]


class PassthroughKeys:
    """Per-person passthrough keys over the encrypted credential store.

    :param store: The credential store; its cipher encrypts the keys.
    """

    def __init__(self, store: CredentialStore) -> None:
        self._store = store

    def set(self, body: Mapping[str, Any], *, user_id: str | None) -> PassthroughKey:
        """Store or replace *user_id*'s key for the origin of ``gateway_url``.

        :param body: ``{"gateway_url": "https://gateway.example.com", "key": "<key>"}``;
            any path of the URL is ignored.
        :raises ManagedConnectionError: On an invalid URL or key.
        """
        unknown = set(body) - _FIELDS
        if unknown:
            raise ManagedConnectionError(f"Unknown passthrough key field {sorted(unknown)[0]!r}")
        origin = gateway_origin_text(_validate_gateway_url(_text(body, "gateway_url", limit=2048)))
        secret = {"key": _secret(body, "key")}
        key_id = passthrough_key_id(origin)
        row = self._store.upsert(
            user_id or LOCAL_OWNER,
            STORE_PROVIDER,
            secret=secret,
            metadata={"gateway_origin": origin},
            account_id=key_id,
        )
        return PassthroughKey(
            key_id, origin, mask_secret(secret["key"]), row.created_at, row.updated_at
        )

    def get(self, key_id: str, *, user_id: str | None) -> PassthroughKey | None:
        """*user_id*'s own key with that id, masked, or ``None``."""
        row = self._store.get(
            user_id or LOCAL_OWNER, STORE_PROVIDER, account_id=key_id, with_secret=True
        )
        if row is None:
            return None
        return PassthroughKey(
            key_id,
            str(row.metadata.get("gateway_origin", "")),
            mask_secret((row.secret or {}).get("key")),
            row.created_at,
            row.updated_at,
        )

    def list(self, *, user_id: str | None) -> list[PassthroughKey]:
        """*user_id*'s own keys, masked, by gateway origin."""
        owner = user_id or LOCAL_OWNER
        found = [
            self.get(row.account_id, user_id=user_id)
            for row in self._store.list_all(provider=STORE_PROVIDER)
            if row.user_id == owner
        ]
        return sorted((key for key in found if key is not None), key=lambda k: k.gateway_origin)

    def delete(self, key_id: str, *, user_id: str | None) -> PassthroughKey | None:
        """Remove *user_id*'s own key; the removed entry, or ``None`` when they have none."""
        found = self.get(key_id, user_id=user_id)
        if found is None:
            return None
        self._store.delete(user_id or LOCAL_OWNER, STORE_PROVIDER, account_id=key_id)
        return found

    def key_for(self, gateway_url: str, *, user_id: str | None) -> str | None:
        """*user_id*'s plaintext key for the origin of *gateway_url*; never log or return.

        ``None`` when they stored none, the URL is unreadable or the key cannot be decrypted.
        """
        try:
            key_id = passthrough_key_id(gateway_origin_text(gateway_url))
        except ValueError:
            return None
        row = self._store.get(
            user_id or LOCAL_OWNER, STORE_PROVIDER, account_id=key_id, with_secret=True
        )
        key = (row.secret or {}).get("key") if row is not None else None
        return key if isinstance(key, str) and key else None
