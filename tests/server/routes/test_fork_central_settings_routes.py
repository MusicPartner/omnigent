"""Admin routes for central settings: listing, status codes, and the push to hosts."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from omnigent._fork.azure_devops_settings import CAP_AZURE_DEVOPS_SERVER
from omnigent._fork.central_settings import registry, state
from omnigent._fork.central_settings.host import HOST_FRAME_KIND
from omnigent._fork.central_settings.routes import create_central_settings_router
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.inner import acp_policy_server_setting as acp_setting
from omnigent.server.feature_flags import Feature
from tests._helpers.fork_central_settings import (
    CHOICE,
    LIST,
    NUMBER,
    TEXT,
    VALUE_CASES,
    ValueCase,
    flagged_settings,
    register_only,
)

ALL_TYPES = {"value_type": ["bool", "string_list", "number", "text"]}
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
    version: str = ""
    sent: list[str] = field(default_factory=list)

    @property
    def hello(self) -> SimpleNamespace:
        return SimpleNamespace(
            name=self.name, capabilities=self.capabilities, version=self.version
        )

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


@pytest.mark.parametrize(
    ("features", "flagged"), [(set(), []), ({Feature.OUTBOUND_PRIVACY}, ["outbound_privacy"])]
)
def test_list_hides_a_setting_whose_feature_is_off(
    features: set[Feature], flagged: list[str]
) -> None:
    client, _ = _client(features=features)
    response = client.get("/v1/central-settings", headers={"X-User": ADMIN})
    assert response.status_code == 200
    assert [row["name"] for row in response.json()["settings"]] == [
        *flagged,
        "acp_policy_all_tools",
        "azure_devops_server",
    ]


def test_a_setting_without_a_feature_is_listed_with_every_flag_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_only(monkeypatch, *flagged_settings(), NUMBER, TEXT, CHOICE)
    client, _ = _client(features=set(), config={"example": {"example_text": "cli"}})
    rows = client.get("/v1/central-settings", params=ALL_TYPES, headers={"X-User": ADMIN}).json()[
        "settings"
    ]
    assert [(row["name"], row["value_type"], row["value"], row["pinned"]) for row in rows] == [
        ("example_number", "number", 200, False),
        ("example_text", "text", "cli", True),
        ("example_choice", "text", "low", False),
    ]
    number, text, choice = rows
    assert (number["minimum"], number["maximum"], number["unit"]) == (0, 500, "tokens")
    assert text["max_length"] == 8
    assert choice["allowed_values"] == ["low", "high"]


def test_an_older_page_that_names_no_types_gets_only_the_types_it_knows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_only(monkeypatch, *registry._registered, NUMBER, TEXT, LIST)
    client, _ = _client(features={Feature.OUTBOUND_PRIVACY})
    rows = client.get("/v1/central-settings", headers={"X-User": ADMIN}).json()["settings"]
    assert [row["name"] for row in rows] == [
        "example_list",
        "outbound_privacy",
        "acp_policy_all_tools",
        "azure_devops_server",
    ]
    assert "minimum" not in rows[1] and "max_length" not in rows[1]


@pytest.mark.parametrize("case", VALUE_CASES)
def test_put_saves_each_type_and_explains_a_refused_value(
    case: ValueCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    register_only(monkeypatch, case.setting)
    store = _Store()
    client, _ = _client(features=set(), store=store)
    path = f"/v1/central-settings/{case.setting.name}"

    def put(value: object) -> Any:
        body = {"mode": "enforced", "value": value}
        return client.put(path, json=body, headers={"X-User": ADMIN})

    for refused, message in case.refused:
        response = put(refused)
        assert response.status_code == 422
        assert message in response.json()["detail"]
    assert store.rows == {}
    response = put(case.given)
    assert (response.status_code, response.json()["value"]) == (200, case.stored)
    assert store.rows[case.setting.name].value == case.stored


@pytest.mark.parametrize(
    ("name", "refused", "accepted"),
    [
        (
            "claude_auto_compact_window",
            {99_999: "at least 100000", 1_000_001: "at most 1000000", "200k": "a whole number"},
            300_000,
        ),
        (
            "claude_client_label",
            {" CLI ": "The name 'CLI' is refused", "": "not be empty", "a\nb": "one line"},
            "my-label",
        ),
    ],
)
def test_the_claude_settings_need_no_flag_and_refuse_a_value_claude_code_would_not_take(
    name: str, refused: dict[object, str], accepted: object
) -> None:
    store = _Store()
    client, _ = _client(features=set(), store=store)
    path = f"/v1/central-settings/{name}"
    for value, message in refused.items():
        body = {"mode": "enforced", "value": value}
        response = client.put(path, json=body, headers={"X-User": ADMIN})
        assert response.status_code == 422
        detail = response.json()["detail"]
        assert detail.startswith((f"{name} must ", "The name "))
        assert message in detail
    assert store.rows == {}
    body = {"mode": "enforced", "value": accepted}
    assert client.put(path, json=body, headers={"X-User": ADMIN}).status_code == 200
    assert store.rows[name].value == accepted


def test_list_is_admin_only() -> None:
    client, _ = _client(features={Feature.OUTBOUND_PRIVACY})
    assert client.get("/v1/central-settings", headers={"X-User": MEMBER}).status_code == 403
    assert client.get("/v1/central-settings").status_code == 401


def test_a_row_reports_its_pin_reason_and_each_hosts_support() -> None:
    connections = {
        "host-new": _Connection("Alpha", [acp_setting.CAP_HOST_SETTING]),
        "host-old": _Connection("Beta", []),
    }
    client, _ = _client(
        features=set(),
        connections=connections,
        config={"acp_policy": {"all_tools": True}},
    )
    row = client.get("/v1/central-settings", headers={"X-User": ADMIN}).json()["settings"][0]
    assert row["name"] == "acp_policy_all_tools"
    assert row["pinned"] is True
    assert row["pinned_source"] == "Set by the server configuration"
    assert row["pinned_key"] == "acp_policy.all_tools"
    assert row["mode"] == "enforced" and row["value"] is True
    assert row["allowed_values"] == [True, False]
    assert row["applies"] == "new_sessions"
    summary = row["host_summary"]
    assert (summary["total"], summary["applies"], summary["unsupported"]) == (2, 1, 1)
    assert [host["host_id"] for host in summary["exceptions"]] == ["host-old"]
    assert summary["exceptions"][0]["reason"] is not None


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
    assert body["host_summary"]["total"] == 2
    assert body["host_summary"]["unsupported"] == 1
    assert [host["host_id"] for host in body["host_summary"]["exceptions"]] == ["host-old"]
    assert store.rows["outbound_privacy"].updated_by == ADMIN
    assert older.sent == []
    [frame] = capable.sent
    payload = json.loads(frame)
    assert payload["kind"] == HOST_FRAME_KIND
    assert payload["settings"] == {"outbound_privacy": True}


def test_a_host_list_change_reaches_the_host_process_as_a_list() -> None:
    capable = _Connection("Alpha", [registry.CAP_CENTRAL_SETTINGS, CAP_AZURE_DEVOPS_SERVER])
    client, _ = _client(
        features=set(),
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
            "/v1/central-settings/outbound_privacy",
            {"mode": "enforced", "value": True},
            set(),
            {},
            True,
            404,
        ),
        (
            "/v1/central-settings/acp_policy_all_tools",
            {"mode": "host_decides", "value": True},
            set(),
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
            "/v1/central-settings/acp_policy_all_tools",
            {"mode": "enforced", "value": "on"},
            set(),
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


class _LoopRecordingStore(_Store):
    """Records whether each database call ran on the event loop."""

    def __init__(self) -> None:
        super().__init__()
        self.on_loop: list[tuple[str, bool]] = []

    def _record(self, call: str) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            on_loop = False
        else:
            on_loop = True
        self.on_loop.append((call, on_loop))

    def read_all(self) -> dict[str, Any]:
        self._record("read_all")
        return super().read_all()

    def write(
        self, name: str, *, mode: str, value: object, actor: str | None, require_admin: bool
    ) -> Any:
        self._record("write")
        return super().write(
            name, mode=mode, value=value, actor=actor, require_admin=require_admin
        )


def test_the_list_and_put_reach_the_database_off_the_event_loop() -> None:
    store = _LoopRecordingStore()
    client, _ = _client(features={Feature.OUTBOUND_PRIVACY}, store=store)
    client.get("/v1/central-settings", headers={"X-User": ADMIN})
    assert set(store.on_loop) == {("read_all", False)}
    store.on_loop.clear()
    client.put(
        "/v1/central-settings/outbound_privacy",
        json={"mode": "enforced", "value": True},
        headers={"X-User": ADMIN},
    )
    # The push to hosts afterwards reads the real store's cache, which the write refreshed.
    assert store.on_loop[0] == ("write", False)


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


_CURRENT = [registry.CAP_CENTRAL_SETTINGS]


def _many_hosts(total: int, unsupported_every: int) -> dict[str, _Connection]:
    """*total* hosts; hosts ``1, 1+every, 1+2*every, ...`` run a client without the setting."""
    connections: dict[str, _Connection] = {}
    for index in range(total):
        caps = [] if index % unsupported_every == 1 else _CURRENT
        connections[f"host-{index:03d}"] = _Connection(f"Host {index:03d}", caps)
    return connections


def _summary(client: TestClient, name: str) -> dict[str, Any]:
    rows = client.get("/v1/central-settings", headers={"X-User": ADMIN}).json()["settings"]
    [row] = [row for row in rows if row["name"] == name]
    return row["host_summary"]


@pytest.mark.parametrize(
    ("total", "expected_applies", "expected_unsupported"),
    [(0, 0, 0), (1, 1, 0), (120, 113, 7)],
    ids=["no-hosts", "one-host", "many-hosts"],
)
def test_summary_counts_every_host_at_any_size(
    total: int, expected_applies: int, expected_unsupported: int
) -> None:
    client, _ = _client(
        features={Feature.OUTBOUND_PRIVACY},
        connections=_many_hosts(total, unsupported_every=17),
    )
    summary = _summary(client, "outbound_privacy")
    assert summary["total"] == total
    assert summary["applies"] == expected_applies
    assert summary["unsupported"] == expected_unsupported
    assert "hosts" not in summary


def test_summary_caps_the_exceptions_and_counts_the_rest() -> None:
    client, _ = _client(
        features={Feature.OUTBOUND_PRIVACY},
        connections=_many_hosts(120, unsupported_every=17),
    )
    summary = _summary(client, "outbound_privacy")
    assert len(summary["exceptions"]) == 5
    assert summary["exceptions_total"] == 7
    assert [host["name"] for host in summary["exceptions"]] == [
        "Host 001",
        "Host 018",
        "Host 035",
        "Host 052",
        "Host 069",
    ]


def test_an_exception_names_the_version_a_host_needs_for_a_host_delivered_setting() -> None:
    client, _ = _client(
        features=set(),
        connections={"host-old": _Connection("Older", [CAP_AZURE_DEVOPS_SERVER], "0.24.0")},
        store=_Store(),
    )
    row = client.get("/v1/central-settings", headers={"X-User": ADMIN}).json()["settings"][1]
    assert row["name"] == "azure_devops_server"
    [exception] = row["host_summary"]["exceptions"]
    assert exception["reason"] == "Runs Omnigent 0.24.0; needs 0.25 or newer"


def test_an_exception_for_a_host_with_an_unknown_version_says_an_older_omnigent() -> None:
    client, _ = _client(
        features=set(),
        connections={"host-old": _Connection("Older", [])},
        store=_Store(),
    )
    row = client.get("/v1/central-settings", headers={"X-User": ADMIN}).json()["settings"][1]
    assert row["name"] == "azure_devops_server"
    [exception] = row["host_summary"]["exceptions"]
    assert exception["reason"] == "Runs an older Omnigent; needs 0.25 or newer"


def test_hosts_page_lists_hosts_that_cannot_apply_first_with_the_total() -> None:
    client, _ = _client(
        features={Feature.OUTBOUND_PRIVACY},
        connections=_many_hosts(120, unsupported_every=17),
    )
    response = client.get(
        "/v1/central-settings/outbound_privacy/hosts",
        params={"limit": 3, "offset": 2},
        headers={"X-User": ADMIN},
    )
    assert response.status_code == 200
    body = response.json()
    assert (body["name"], body["total"], body["offset"], body["limit"]) == (
        "outbound_privacy",
        120,
        2,
        3,
    )
    # The seven hosts that cannot apply come first, so offset 2 starts inside them.
    assert [host["name"] for host in body["hosts"]] == ["Host 035", "Host 052", "Host 069"]


def test_hosts_page_defaults_to_fifty_rows() -> None:
    client, _ = _client(
        features={Feature.OUTBOUND_PRIVACY}, connections=_many_hosts(120, unsupported_every=17)
    )
    body = client.get(
        "/v1/central-settings/outbound_privacy/hosts", headers={"X-User": ADMIN}
    ).json()
    assert (body["limit"], len(body["hosts"]), body["total"]) == (50, 50, 120)


def test_hosts_page_filters_by_status_and_by_name() -> None:
    client, _ = _client(
        features={Feature.OUTBOUND_PRIVACY},
        connections=_many_hosts(120, unsupported_every=17),
    )
    path = "/v1/central-settings/outbound_privacy/hosts"
    unsupported = client.get(
        path, params={"status": "unsupported"}, headers={"X-User": ADMIN}
    ).json()
    assert (unsupported["total"], len(unsupported["hosts"])) == (7, 7)
    assert {host["status"] for host in unsupported["hosts"]} == {"unsupported"}

    applies = client.get(path, params={"status": "applies", "limit": 1}, headers={"X-User": ADMIN})
    assert applies.json()["total"] == 113

    by_name = client.get(path, params={"q": "HOST 01"}, headers={"X-User": ADMIN}).json()
    assert by_name["total"] == 10
    names = [f"Host {i:03d}" for i in range(10, 20)]
    assert [host["name"] for host in by_name["hosts"]] == ["Host 018", *names[:8], "Host 019"]


def test_hosts_page_is_empty_when_no_host_matches() -> None:
    client, _ = _client(
        features={Feature.OUTBOUND_PRIVACY}, connections=_many_hosts(1, unsupported_every=17)
    )
    body = client.get(
        "/v1/central-settings/outbound_privacy/hosts",
        params={"q": "nobody"},
        headers={"X-User": ADMIN},
    ).json()
    assert (body["total"], body["hosts"]) == (0, [])


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 101}, {"offset": -1}, {"status": "offline"}, {"q": "x" * 201}],
    ids=["limit-too-small", "limit-too-large", "negative-offset", "unknown-status", "query-long"],
)
def test_hosts_page_rejects_bad_paging_and_filters(params: dict[str, object]) -> None:
    client, _ = _client(features={Feature.OUTBOUND_PRIVACY})
    response = client.get(
        "/v1/central-settings/outbound_privacy/hosts", params=params, headers={"X-User": ADMIN}
    )
    assert response.status_code == 422


def test_hosts_page_accepts_the_largest_page() -> None:
    client, _ = _client(
        features={Feature.OUTBOUND_PRIVACY}, connections=_many_hosts(120, unsupported_every=17)
    )
    body = client.get(
        "/v1/central-settings/outbound_privacy/hosts",
        params={"limit": 100},
        headers={"X-User": ADMIN},
    ).json()
    assert len(body["hosts"]) == 100


def test_hosts_page_refuses_unknown_and_disabled_settings_and_members() -> None:
    client, _ = _client(features=set())
    assert (
        client.get("/v1/central-settings/runner_pool/hosts", headers={"X-User": ADMIN}).status_code
        == 404
    )
    assert (
        client.get(
            "/v1/central-settings/outbound_privacy/hosts", headers={"X-User": ADMIN}
        ).status_code
        == 404
    )
    client, _ = _client(features={Feature.OUTBOUND_PRIVACY})
    assert (
        client.get(
            "/v1/central-settings/outbound_privacy/hosts", headers={"X-User": MEMBER}
        ).status_code
        == 403
    )
    assert client.get("/v1/central-settings/outbound_privacy/hosts").status_code == 401
