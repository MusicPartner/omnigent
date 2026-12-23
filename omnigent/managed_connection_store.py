"""The rows of managed connections: the one place their keys are read and written.

Each connection is a row of the shared encrypted credential store, told apart by its id.
See ``designs/CREDENTIAL_STORE.md``.
"""

from __future__ import annotations

import json
from collections.abc import Collection
from typing import Any

from sqlalchemy.orm import Session

from omnigent.db.account_authority import require_active_account
from omnigent.db.db_models import SqlConnection, current_workspace_id
from omnigent.db.utils import (
    get_or_create_engine,
    make_named_managed_session_maker,
    now_epoch,
    run_write_transaction,
)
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
        engine = get_or_create_engine(credentials.storage_location)
        prefix = "omnigent.managed_connection_store"
        self._session = make_named_managed_session_maker(engine, query_name_prefix=prefix)
        self._session_immediate = make_named_managed_session_maker(
            engine, query_name_prefix=prefix, immediate=True
        )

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

    def version(self, owner: str, connection_id: str) -> tuple[str, str] | None:
        """What the row holds, for :meth:`save_metadata`; take it before reading the row.

        The keys are in it as ciphertext, which differs after every save, also of the same
        key. ``updated_at`` would miss a change made within the same second.
        """
        with self._session("version") as session:
            row = session.get(SqlConnection, _primary_key(owner, connection_id))
            return (row.secret_enc, row.metadata_json) if row else None

    def save_metadata(
        self,
        owner: str,
        connection_id: str,
        metadata: dict[str, Any],
        *,
        version: tuple[str, str] | None,
    ) -> None:
        """Replace everything but the keys, unless the row is no longer at *version*.

        The row stays locked between the comparison and the write, so this holds for
        every server on the database.
        """
        metadata_json = json.dumps(metadata)
        updated_at = now_epoch()

        def write(session: Session) -> None:
            require_active_account(session, owner)
            key = _primary_key(owner, connection_id)
            row = session.get(SqlConnection, key, with_for_update=True)
            if row is not None and (row.secret_enc, row.metadata_json) == version:
                row.metadata_json = metadata_json
                row.updated_at = updated_at

        run_write_transaction(self._session_immediate, "save_metadata", write)

    def delete(self, owner: str, connection_id: str) -> bool:
        """Remove the row; ``False`` when there is none."""
        return self._credentials.delete(owner, STORE_PROVIDER, account_id=connection_id)


def _primary_key(owner: str, connection_id: str) -> tuple[int, str, str, str]:
    return (current_workspace_id(), owner, STORE_PROVIDER, connection_id)
