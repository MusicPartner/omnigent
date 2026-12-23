"""The rows of managed connections: the one place their keys are read and written.

Each connection is a row of the shared encrypted credential store, told apart by its id.
See ``designs/CREDENTIAL_STORE.md``.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from omnigent.entities import ProviderConnection
from omnigent.stores.credential_store.sqlalchemy_store import CredentialStore

#: Credential-store provider key for these rows, and the broker provider segment.
STORE_PROVIDER = "managed_connections"


class ManagedConnectionStore:
    """Reads and writes connection rows; a returned row hides its keys in ``repr``.

    :param credentials: The credential store; its cipher encrypts the keys.
    """

    def __init__(self, credentials: CredentialStore) -> None:
        self._credentials = credentials

    def read(self, owner: str, connection_id: str) -> ProviderConnection | None:
        """The row with its keys; ``secret`` is ``None`` when they cannot be decrypted."""
        return self._credentials.get(
            owner, STORE_PROVIDER, account_id=connection_id, with_secret=True
        )

    def metadata(self, owner: str, connection_id: str) -> dict[str, Any]:
        """Everything stored but the keys; empty when there is no row."""
        row = self._credentials.get(owner, STORE_PROVIDER, account_id=connection_id)
        return row.metadata if row else {}

    def owned_by(self, owners: Collection[str]) -> list[ProviderConnection]:
        """The rows of *owners*, without their keys."""
        rows = self._credentials.list_all(provider=STORE_PROVIDER)
        return [row for row in rows if row.user_id in owners]

    def save(
        self, owner: str, connection_id: str, *, keys: dict[str, Any], metadata: dict[str, Any]
    ) -> ProviderConnection:
        """Create the row, or replace its keys and metadata."""
        return self._credentials.upsert(
            owner, STORE_PROVIDER, secret=keys, metadata=metadata, account_id=connection_id
        )

    def delete(self, owner: str, connection_id: str) -> bool:
        """Remove the row; ``False`` when there is none."""
        return self._credentials.delete(owner, STORE_PROVIDER, account_id=connection_id)
