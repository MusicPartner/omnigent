"""Admin routes for central settings: listing, status codes, and the push to hosts."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from omnigent._fork.central_settings import registry, state
from omnigent._fork.central_settings.host import HOST_FRAME_KIND
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.server.feature_flags import Feature
from omnigent.server.routes.central_settings import create_central_settings_router

ADMIN = "admin-1"
MEMBER = "member-1"


class _Auth:
    """Reads the caller from the ``X-User`` header."""

    def get_user_id(self, request: Request) -> str | None:
        return request.headers.get("X-User")


class _Permissions:
    def __init__(self, admins: set[str]) -> None:
        self._admins = admins

    def is_admin(self, user_id: str) -> bool:
        return user_id in self._admins


@dataclass
class _Connection:
    name: str
    capabilities: list[str]
    sent: list[str] = field(default_factory=list)

    @property
    def hello(self) -> SimpleNamespace:
        return SimpleNamespace(name=self.name, capabilities=self.capabilities)

    def enqueue(self, data: str, **_: Any) -> None:
        self.sent.append(data)


class _Hosts:
    def __init__(self, connections: dict[str, _Connection]) -> None:
        self._connections = connections

    def online_host_ids(self, workspace_id: int | None = None) -> list[str]:
        return list(self._connections)

    def get(self, host_id: str, workspace_id: int | None = None) -> _Connection | None:
        return self._connections.get(host_id)


class _Store:
    """Stored rows by name; writes are recorded."""

    def __init__(self) -> None:
        self.rows: dict[str, Any] = {}

    def read_all(self) -> dict[str, Any]:
        return dict(self.rows)

    def write(
        self, name: str, *, mode: str, value: object, actor: str | None, require_admin: bool
    ) -> Any:
        previous = self.rows.get(name)
        self.rows[name] = SimpleNamespace(mode=mode, value=value, updated_by=actor, updated_at="")
        return previous


@pytest.fixture(autouse=True)
def clean_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Iterator[None]:
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "state"))
    state.configure_server(None)
    state._applied = None
    yield
    state.configure_server(None)
    state._applied = None


def _client(
    *,
    features: set[Feature],
    connections: dict[str, _Connection] | None = None,
    store: _Store | None = None,
    config: dict[str, object] | None = None,
    admins: frozenset[str] = frozenset({ADMIN}),
) -> tuple[TestClient, dict[str, _Connection]]:
    hosts = connections if connections is not None else {}
    central = state.build_central_settings(
        config=config or {},
        environ={},
        store=store,
        feature_enabled=lambda feature: feature in features,
    )
    app = FastAPI()

    @app.exception_handler(OmnigentError)
    async def _map_error(request: Request, exc: OmnigentError) -> JSONResponse:
        status = {ErrorCode.FORBIDDEN: 403, ErrorCode.UNAUTHORIZED: 401}.get(exc.code, 500)
        return JSONResponse(status_code=status, content={"detail": str(exc)})

    app.state.host_registry = _Hosts(hosts)
    app.include_router(
        create_central_settings_router(
            central,
            auth_provider=_Auth(),  # type: ignore[arg-type]
            permission_store=_Permissions(set(admins)),  # type: ignore[arg-type]
        ),
        prefix="/v1",
    )
    return TestClient(app), hosts


def test_list_shows_only_the_settings_whose_feature_is_on() -> None:
    client, _ = _client(features={Feature.OUTBOUND_PRIVACY, Feature.REQUEST_SECRET})
    response = client.get("/v1/central-settings", headers={"X-User": ADMIN})
    assert response.status_code == 200
    assert [row["name"] for row in response.json()["settings"]] == [
        "outbound_privacy",
        "request_secret",
    ]


def test_list_is_admin_only() -> None:
    client, _ = _client(features={Feature.OUTBOUND_PRIVACY})
    assert client.get("/v1/central-settings", headers={"X-User": MEMBER}).status_code == 403
    assert client.get("/v1/central-settings").status_code == 401


def test_a_row_reports_its_pin_reason_and_each_hosts_support() -> None:
    connections = {
        "host-new": _Connection("Alpha", [registry.CAP_ACP_POLICY_ALL_TOOLS]),
        "host-old": _Connection("Beta", []),
    }
    client, _ = _client(
        features={Feature.ACP_POLICY_ALL_TOOLS},
        connections=connections,
        config={"acp_policy": {"all_tools": True}},
    )
    row = client.get("/v1/central-settings", headers={"X-User": ADMIN}).json()["settings"][0]
    assert row["name"] == "acp_policy_all_tools"
    assert row["pinned"] is True
    assert row["pinned_reason"] == "set by the server configuration (acp_policy.all_tools)"
    assert row["mode"] == "enforced" and row["value"] is True
    assert row["allowed_values"] == [True, False]
    assert row["applies"] == "new_sessions"
    assert {host["host_id"]: host["status"] for host in row["hosts"]} == {
        "host-new": "applies",
        "host-old": "unsupported",
    }


def test_put_stores_the_value_returns_the_row_and_pushes_to_capable_hosts() -> None:
    capable = _Connection("Alpha", [registry.CAP_CENTRAL_SETTINGS])
    older = _Connection("Beta", [])
    store = _Store()
    client, _ = _client(
        features={Feature.OUTBOUND_PRIVACY},
        connections={"host-new": capable, "host-old": older},
        store=store,
    )
    response = client.put(
        "/v1/central-settings/outbound_privacy",
        json={"mode": "enforced", "value": True},
        headers={"X-User": ADMIN},
    )
    assert response.status_code == 200
    body = response.json()
    assert (body["name"], body["mode"], body["value"]) == ("outbound_privacy", "enforced", True)
    assert body["applies"] == "now"
    assert {host["host_id"]: host["status"] for host in body["hosts"]} == {
        "host-new": "applies",
        "host-old": "unsupported",
    }
    assert store.rows["outbound_privacy"].updated_by == ADMIN
    assert older.sent == []
    [frame] = capable.sent
    payload = json.loads(frame)
    assert payload["kind"] == HOST_FRAME_KIND
    assert payload["settings"] == {"outbound_privacy": True}


def test_a_host_list_change_reaches_the_host_process_as_a_list() -> None:
    capable = _Connection(
        "Alpha", [registry.CAP_CENTRAL_SETTINGS, registry.CAP_AZURE_DEVOPS_SERVER]
    )
    client, _ = _client(
        features={Feature.AZURE_DEVOPS_SERVER},
        connections={"host-new": capable},
        store=_Store(),
    )
    response = client.put(
        "/v1/central-settings/azure_devops_server",
        json={"mode": "enforced", "value": "devops.example.com/tfs, tools.example.org:8443@7.0"},
        headers={"X-User": ADMIN},
    )
    assert response.status_code == 200
    assert response.json()["value"] == ["devops.example.com/tfs", "tools.example.org:8443@7.0"]
    assert json.loads(capable.sent[-1])["settings"] == {
        "azure_devops_server": ["devops.example.com/tfs", "tools.example.org:8443@7.0"]
    }


@pytest.mark.parametrize(
    ("path", "body", "features", "config", "store", "status"),
    [
        (
            "/v1/central-settings/runner_pool",
            {"mode": "enforced", "value": True},
            {Feature.OUTBOUND_PRIVACY},
            {},
            True,
            404,
        ),
        (
            "/v1/central-settings/request_secret",
            {"mode": "enforced", "value": True},
            {Feature.OUTBOUND_PRIVACY},
            {},
            True,
            404,
        ),
        (
            "/v1/central-settings/acp_policy_all_tools",
            {"mode": "host_decides", "value": True},
            {Feature.ACP_POLICY_ALL_TOOLS},
            {"acp_policy": {"all_tools": True}},
            True,
            409,
        ),
        (
            "/v1/central-settings/outbound_privacy",
            {"mode": "maybe", "value": True},
            {Feature.OUTBOUND_PRIVACY},
            {},
            True,
            422,
        ),
        (
            "/v1/central-settings/outbound_privacy",
            {"mode": "enforced", "value": False},
            {Feature.OUTBOUND_PRIVACY},
            {},
            True,
            422,
        ),
        (
            "/v1/central-settings/request_secret",
            {"mode": "enforced", "value": "on"},
            {Feature.REQUEST_SECRET},
            {},
            True,
            422,
        ),
        (
            "/v1/central-settings/outbound_privacy",
            {"mode": "enforced", "value": True},
            {Feature.OUTBOUND_PRIVACY},
            {},
            False,
            503,
        ),
    ],
    ids=[
        "unknown-name",
        "feature-off",
        "pinned",
        "bad-mode",
        "bad-enforced-value",
        "non-boolean-value",
        "no-database",
    ],
)
def test_put_reports_each_refusal_with_its_status(
    path: str,
    body: dict[str, object],
    features: set[Feature],
    config: dict[str, object],
    store: bool,
    status: int,
) -> None:
    client, _ = _client(
        features=features,
        config=config,
        store=_Store() if store else None,
    )
    response = client.put(path, json=body, headers={"X-User": ADMIN})
    assert response.status_code == status


def test_put_by_a_member_is_forbidden_and_stores_nothing() -> None:
    store = _Store()
    client, _ = _client(features={Feature.OUTBOUND_PRIVACY}, store=store)
    response = client.put(
        "/v1/central-settings/outbound_privacy",
        json={"mode": "enforced", "value": True},
        headers={"X-User": MEMBER},
    )
    assert response.status_code == 403
    assert store.rows == {}
