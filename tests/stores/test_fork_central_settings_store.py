"""The central settings store: rows under the reserved owner, a short read cache, damaged rows."""

from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.orm import Session

from omnigent.db.db_models import SqlPreference, workspace_scope
from omnigent.db.utils import get_or_create_engine
from omnigent.stores.central_settings_store import (
    CACHE_SECONDS,
    CENTRAL_SETTINGS_OWNER,
    CentralSettingsStore,
)
from tests.test_harness_versions import _Clock


def test_a_write_round_trips_and_returns_the_previous_row(db_uri: str) -> None:
    store = CentralSettingsStore(db_uri)
    assert store.read_all() == {}
    assert (
        store.write(
            "azure_devops_server",
            mode="enforced",
            value=["dev.example.com"],
            actor=None,
            require_admin=False,
        )
        is None
    )
    stored = store.read_all()["azure_devops_server"]
    assert (stored.mode, stored.value, stored.updated_by) == (
        "enforced",
        ["dev.example.com"],
        None,
    )
    assert stored.updated_at.endswith("Z")

    previous = store.write(
        "azure_devops_server",
        mode="host_decides",
        value=[],
        actor=None,
        require_admin=False,
    )
    assert previous is not None and previous.mode == "enforced"
    assert store.read_all()["azure_devops_server"].mode == "host_decides"


def test_rows_live_under_the_reserved_owner_only(db_uri: str) -> None:
    store = CentralSettingsStore(db_uri)
    store.write(
        "acp_policy_all_tools", mode="enforced", value=True, actor=None, require_admin=False
    )
    with Session(get_or_create_engine(db_uri)) as session:
        owners = (
            session.query(SqlPreference.user_id)
            .filter(SqlPreference.key == "acp_policy_all_tools")
            .all()
        )
    assert owners == [(CENTRAL_SETTINGS_OWNER,)]


def test_reads_are_cached_until_the_ttl_or_a_local_write(db_uri: str) -> None:
    clock = _Clock()
    store = CentralSettingsStore(db_uri, clock=clock)
    store.write(
        "acp_policy_all_tools", mode="enforced", value=True, actor=None, require_admin=False
    )
    assert "acp_policy_all_tools" in store.read_all()

    # Another process changes the row; this one keeps its cached view until the TTL passes.
    engine = get_or_create_engine(db_uri)
    with Session(engine) as session, session.begin():
        session.execute(
            update(SqlPreference)
            .where(SqlPreference.user_id == CENTRAL_SETTINGS_OWNER)
            .values(value='{"mode": "host_decides", "value": true}')
        )
    clock.now += CACHE_SECONDS - 1
    assert store.read_all()["acp_policy_all_tools"].mode == "enforced"
    clock.now += 2
    assert store.read_all()["acp_policy_all_tools"].mode == "host_decides"


def test_a_local_write_drops_the_cache_at_once(db_uri: str) -> None:
    clock = _Clock()
    store = CentralSettingsStore(db_uri, clock=clock)
    store.write(
        "acp_policy_all_tools", mode="enforced", value=True, actor=None, require_admin=False
    )
    store.read_all()
    store.write(
        "acp_policy_all_tools", mode="host_decides", value=False, actor=None, require_admin=False
    )
    assert store.read_all()["acp_policy_all_tools"].mode == "host_decides"


def test_the_cache_keeps_each_workspace_apart(db_uri: str) -> None:
    store = CentralSettingsStore(db_uri, clock=_Clock())
    with workspace_scope(101):
        store.write(
            "acp_policy_all_tools", mode="enforced", value=True, actor=None, require_admin=False
        )
        assert "acp_policy_all_tools" in store.read_all()
    with workspace_scope(102):
        assert store.read_all() == {}
        store.write(
            "acp_policy_all_tools",
            mode="host_decides",
            value=False,
            actor=None,
            require_admin=False,
        )
    with workspace_scope(101):
        assert store.read_all()["acp_policy_all_tools"].mode == "enforced"


def test_a_damaged_row_reads_as_not_set(db_uri: str) -> None:
    store = CentralSettingsStore(db_uri)
    store.write(
        "acp_policy_all_tools", mode="enforced", value=True, actor=None, require_admin=False
    )
    engine = get_or_create_engine(db_uri)
    with Session(engine) as session, session.begin():
        session.execute(
            update(SqlPreference)
            .where(SqlPreference.key == "acp_policy_all_tools")
            .values(value="not json")
        )
    assert store.read_all() == {}
