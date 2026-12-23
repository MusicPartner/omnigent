"""The rows of managed connections: the one place their keys are read and written.

Each connection is a row of the shared encrypted credential store, told apart by its id.
See ``designs/CREDENTIAL_STORE.md``.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterator
from contextlib import contextmanager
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
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.stores.credential_store.secret_cipher import SecretTooLargeError
from omnigent.stores.credential_store.sqlalchemy_store import (
    CredentialStore,
    _check_encrypted_size,
    _enc_context,
)

#: Credential-store provider key for these rows, and the broker provider segment.
STORE_PROVIDER = "managed_connections"


class ManagedConnectionStore:
    """Reads and writes connection rows; a returned row hides its keys in ``repr``.

    :param credentials: The credential store; its cipher encrypts the keys.
    """

    def __init__(self, credentials: CredentialStore) -> None:
        self._credentials = credentials
        engine = get_or_create_engine(credentials.storage_location)
        self._dialect = engine.dialect.name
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
        """Create the row."""
        with _naming_large_keys(keys):
            return self._credentials.upsert(
                owner, STORE_PROVIDER, secret=keys, metadata=metadata, account_id=connection_id
            )

    def version(self, owner: str, connection_id: str) -> tuple[str, str] | None:
        """What the row holds, for :meth:`replace`; take it before reading the row.

        The keys are in it as ciphertext, which differs after every save, also of the same
        key. ``updated_at`` would miss a change made within the same second.
        """
        with self._session("version") as session:
            row = session.get(SqlConnection, _primary_key(owner, connection_id))
            return (row.secret_enc, row.metadata_json) if row else None

    def replace(
        self,
        owner: str,
        connection_id: str,
        metadata: dict[str, Any],
        *,
        version: tuple[str, str] | None,
        keys: dict[str, Any] | None = None,
    ) -> int | None:
        """Replace the metadata, and the keys when given, of the row still at *version*.

        The row stays locked between the comparison and the write, so this holds for
        every server on the database.

        :returns: The new ``updated_at``; ``None`` when the row changed or is gone, and
            nothing was written.
        """
        primary_key = _primary_key(owner, connection_id)
        metadata_json = json.dumps(metadata)
        secret_enc: str | None = None
        if keys is not None:
            # As the credential store writes them; it has no conditional write to call.
            context = _enc_context(*primary_key)
            with _naming_large_keys(keys):
                secret_enc = self._credentials._cipher.encrypt(json.dumps(keys), context=context)
                _check_encrypted_size(secret_enc, self._dialect)
        updated_at = now_epoch()

        def write(session: Session) -> int | None:
            require_active_account(session, owner)
            row = session.get(SqlConnection, primary_key, with_for_update=True)
            if row is None or (row.secret_enc, row.metadata_json) != version:
                return None
            if secret_enc is not None:
                row.secret_enc = secret_enc
            row.metadata_json = metadata_json
            row.updated_at = updated_at
            return updated_at

        return run_write_transaction(self._session_immediate, "replace", write)

    def delete(self, owner: str, connection_id: str) -> bool:
        """Remove the row; ``False`` when there is none."""
        return self._credentials.delete(owner, STORE_PROVIDER, account_id=connection_id)


def _primary_key(owner: str, connection_id: str) -> tuple[int, str, str, str]:
    return (current_workspace_id(), owner, STORE_PROVIDER, connection_id)


@contextmanager
def _naming_large_keys(keys: Collection[str]) -> Iterator[None]:
    """Refuse *keys* the cipher or database cannot hold; they are stored as one value.

    :param keys: The stored keys by field name; only the names enter the message.
    :raises OmnigentError: ``INVALID_INPUT``, saying which keys to shorten.
    """
    try:
        yield
    except SecretTooLargeError as exc:
        raise OmnigentError(
            f"The connection's keys are too large to store. Shorten {' or '.join(keys)}. {exc}",
            code=ErrorCode.INVALID_INPUT,
        ) from None
