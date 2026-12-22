"""Stored mode and value of each central setting, in the ``preferences`` table.

One row per setting under a reserved owner, so no schema change is needed. Reads are cached
for a short time in this process and dropped when this process writes.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import LargeBinary, select, type_coerce
from sqlalchemy.orm import Session

from omnigent.db.account_authority import lock_account, require_active_account
from omnigent.db.compression import decode
from omnigent.db.db_models import SqlPreference, current_workspace_id
from omnigent.db.preference_rows import upsert_preference_row
from omnigent.db.utils import (
    SchemaPolicy,
    get_or_create_engine,
    make_named_managed_session_maker,
    run_write_transaction,
    schema_options,
)
from omnigent.errors import ErrorCode, OmnigentError

_LOGGER = logging.getLogger(__name__)
# Reserved owner of the central settings rows; account user names start with a letter or digit.
CENTRAL_SETTINGS_OWNER = "__fork_central_settings__"
CACHE_SECONDS = 30.0
_MAX_STORED_BYTES = 64 * 1024


@dataclass(frozen=True)
class StoredSetting:
    """One setting's stored mode and value.

    :ivar mode: ``"host_decides"`` or ``"enforced"``.
    :ivar value: The JSON form of the value (a bool, number, text or list of text).
    :ivar updated_by: The admin account that last changed it, or ``None`` without accounts.
    :ivar updated_at: UTC timestamp, ``YYYY-MM-DDTHH:MM:SSZ``.
    """

    mode: str
    value: Any
    updated_by: str | None
    updated_at: str


def _parse_row(raw: bytes | str | memoryview | None, name: str) -> StoredSetting | None:
    """Decode one stored row; a damaged row reads as not set."""
    if raw is None:
        return None
    try:
        payload = json.loads(decode(raw, max_decoded_bytes=_MAX_STORED_BYTES) or "")
        return StoredSetting(
            mode=str(payload["mode"]),
            value=payload["value"],
            updated_by=payload.get("updated_by"),
            updated_at=str(payload.get("updated_at", "")),
        )
    except (ValueError, TypeError, KeyError, AttributeError):
        _LOGGER.warning("ignoring unreadable central setting row %s", name)
        return None


class CentralSettingsStore:
    """Reads and writes each central setting's stored mode and value."""

    def __init__(
        self,
        storage_location: str,
        *,
        schema_policy: SchemaPolicy = "create",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Initialize the store.

        :param storage_location: SQLAlchemy database URI, e.g. ``"sqlite:///omnigent.db"``.
        :param clock: Monotonic clock for the read cache; tests pass a fake.
        """
        self._engine = get_or_create_engine(storage_location, **schema_options(schema_policy))
        self._session = make_named_managed_session_maker(
            self._engine, query_name_prefix="omnigent.central_settings"
        )
        self._session_immediate = make_named_managed_session_maker(
            self._engine, query_name_prefix="omnigent.central_settings", immediate=True
        )
        self._clock = clock
        self._lock = threading.Lock()
        # Workspace id -> (load time, settings); one server process serves many workspaces.
        self._cached: dict[int, tuple[float, dict[str, StoredSetting]]] = {}
        self._writes = 0

    def read_all(self) -> dict[str, StoredSetting]:
        """The current workspace's stored settings by name, from the cache when it is fresh."""
        workspace_id = current_workspace_id()
        with self._lock:
            cached = self._cached.get(workspace_id)
            if cached is not None and self._clock() - cached[0] < CACHE_SECONDS:
                return cached[1]
            writes = self._writes
        loaded = self._load()
        with self._lock:
            # A read overtaken by a write must not bring back the rows from before it.
            if writes == self._writes:
                self._cached[workspace_id] = (self._clock(), loaded)
            elif workspace_id not in self._cached:
                self._cached[workspace_id] = (-math.inf, loaded)
        return loaded

    def cached(self) -> dict[str, StoredSetting] | None:
        """The current workspace's settings as last read, however old; ``None`` if never read.

        Never reads the database, so it is safe on the event loop.
        """
        with self._lock:
            cached = self._cached.get(current_workspace_id())
        return None if cached is None else cached[1]

    def _load(self) -> dict[str, StoredSetting]:
        stmt = select(SqlPreference.key, type_coerce(SqlPreference.value, LargeBinary)).where(
            SqlPreference.workspace_id == current_workspace_id(),
            SqlPreference.user_id == CENTRAL_SETTINGS_OWNER,
        )
        with self._session("read_central_settings") as session:
            rows = session.execute(stmt).tuples().all()
        loaded: dict[str, StoredSetting] = {}
        for key, raw in rows:
            parsed = _parse_row(raw, key)
            if parsed is not None:
                loaded[key] = parsed
        return loaded

    def write(
        self,
        name: str,
        *,
        mode: str,
        value: object,
        actor: str | None,
        require_admin: bool,
    ) -> StoredSetting | None:
        """Store *name*'s mode and value on behalf of *actor*; return the previous row.

        The actor is checked again under its account lock in the write's transaction, so a
        request in flight when the actor was demoted cannot land.

        :raises OmnigentError: the actor's account is revoked, or it is no longer an admin.
        """
        now = datetime.now(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
        payload = json.dumps(
            {"mode": mode, "value": value, "updated_by": actor, "updated_at": now}
        )
        previous: list[StoredSetting | None] = []

        def write(session: Session) -> None:
            require_active_account(session, actor)
            if require_admin and actor is not None:
                row = lock_account(session, actor)
                if row is not None and not row.is_admin:
                    raise OmnigentError(
                        "Admin privileges required to change central settings",
                        code=ErrorCode.FORBIDDEN,
                    )
            current = session.scalar(
                select(type_coerce(SqlPreference.value, LargeBinary)).where(
                    SqlPreference.workspace_id == current_workspace_id(),
                    SqlPreference.user_id == CENTRAL_SETTINGS_OWNER,
                    SqlPreference.key == name,
                )
            )
            previous.append(_parse_row(current, name))
            upsert_preference_row(session, user_id=CENTRAL_SETTINGS_OWNER, key=name, value=payload)

        run_write_transaction(self._session_immediate, "write_central_setting", write)
        with self._lock:
            self._writes += 1
            # Stale, not dropped: a launch encoded before the next read keeps the previous rows.
            cached = self._cached.get(current_workspace_id())
            if cached is not None:
                self._cached[current_workspace_id()] = (-math.inf, cached[1])
        return previous[0] if previous else None
