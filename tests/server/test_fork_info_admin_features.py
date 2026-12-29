"""``GET /v1/info`` tells the web which fork-only flags are on."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy.exc import OperationalError

from omnigent._fork import server_app
from omnigent._fork.central_settings import state
from omnigent._fork.project_connection_runner import server_may_have_connections
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.stores.central_settings_store import CentralSettingsStore


@pytest.mark.asyncio
async def test_info_reports_the_fork_web_flags_off_by_default(client: httpx.AsyncClient) -> None:
    resp = await client.get("/v1/info")

    assert resp.status_code == 200
    features = resp.json()["features"]
    assert features["outbound_privacy"] is features["azure_devops_server"] is False
    # Always on: a runner or web client of an earlier build still asks.
    assert features["unattended_sessions"] is features["project_connections"] is True
    assert await server_may_have_connections(client) is True


@pytest.mark.asyncio
async def test_info_reports_outbound_privacy_while_the_server_enforces_it(
    client: httpx.AsyncClient, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    central = state.server_view()
    assert central is not None
    monkeypatch.setattr(central, "_store", CentralSettingsStore(db_uri))
    for mode, reported in (("enforced", True), ("host_decides", False)):
        central.set_value(
            "outbound_privacy", mode=mode, value=True, actor=None, require_admin=False
        )
        features = (await client.get("/v1/info")).json()["features"]
        assert features["outbound_privacy"] is reported


@pytest.mark.parametrize(
    ("hosts", "offered"),
    [(["devops.example.com/tfs"], True), (["dev.azure.com"], False), (None, False)],
)
def test_a_server_that_just_started_offers_azure_devops_while_it_names_a_server_host(
    db_uri: str, monkeypatch: pytest.MonkeyPatch, hosts: list[str] | None, offered: bool
) -> None:
    monkeypatch.setattr(state, "_server", None)
    monkeypatch.delenv("OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS", raising=False)
    if hosts is not None:
        CentralSettingsStore(db_uri).write(
            "azure_devops_server", mode="enforced", value=hosts, actor=None, require_admin=False
        )
    accounts: Any = SimpleNamespace(storage_location=db_uri)
    server = server_app.prepare({}, resolve_feature_flags({}), accounts, {})
    features: dict[str, bool] = {}
    server.add_frontend_features(features)
    assert features["azure_devops_server"] is offered
    assert features["outbound_privacy"] is False
    server.central_settings.set_value(
        "outbound_privacy", mode="enforced", value=True, actor=None, require_admin=False
    )
    server.add_frontend_features(features)
    assert features["outbound_privacy"] is True


def test_a_server_starts_while_its_settings_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(state, "_server", None)
    accounts: Any = SimpleNamespace(storage_location=f"sqlite:///{tmp_path / 'chat.db'}")

    def unreadable(_store: CentralSettingsStore) -> dict[str, Any]:
        raise OperationalError("SELECT", {}, Exception("no such table: preferences"))

    monkeypatch.setattr(CentralSettingsStore, "_load", unreadable)
    server = server_app.prepare({}, resolve_feature_flags({}), accounts, {})
    features: dict[str, bool] = {}
    server.add_frontend_features(features)
    assert features["azure_devops_server"] is False
    # Not known counts as on: the web asks GitHub for no picture until the settings are read.
    assert features["outbound_privacy"] is True
    monkeypatch.setattr(CentralSettingsStore, "_load", lambda _store: {})
    server.central_settings.enforced_value("outbound_privacy")
    server.add_frontend_features(features)
    assert features["outbound_privacy"] is False
