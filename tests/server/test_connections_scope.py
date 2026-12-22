"""The ``connections`` token scope: manage connections and bindings, never run sessions."""

from __future__ import annotations

import jwt
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocket

from omnigent.server.accounts_config import AccountsConfig
from omnigent.server.auth import AccountAuthenticationMiddleware, UnifiedAuthProvider
from omnigent.server.routes.client_credentials import MachineClientConfig
from omnigent.server.routes.device_auth import mint_delegated_token
from omnigent.server.token_scopes import CONNECTIONS_SCOPE, connections_scope_allows
from tests.server.test_client_credentials import (
    _CLIENT_ID,
    _CLIENT_SECRET,
    _COOKIE_SECRET,
    _MACHINE_SUB,
    _clear,
    _client,
    _configure,
    _make_oidc_provider,
)

ALLOWED = [
    ("GET", "/v1/managed-connections"),
    ("POST", "/v1/managed-connections"),
    ("GET", "/v1/managed-connections/abc"),
    ("PATCH", "/v1/managed-connections/abc"),
    ("DELETE", "/v1/managed-connections/abc"),
    ("GET", "/v1/projects"),
    ("GET", "/v1/projects/p1"),
    ("GET", "/v1/projects/p1/connections/claude"),
    ("PUT", "/v1/projects/p1/connections/claude"),
    ("DELETE", "/v1/projects/p1/connections/codex"),
    ("GET", "/health"),
]
DENIED = [
    ("POST", "/v1/sessions"),
    ("GET", "/v1/sessions"),
    ("POST", "/v1/sessions/s1/messages"),
    ("GET", "/v1/agents"),
    ("GET", "/v1/hosts"),
    ("GET", "/v1/runners"),
    ("GET", "/v1/mcp"),
    ("GET", "/auth/users"),
    ("POST", "/v1/projects"),
    ("PUT", "/v1/projects/p1"),
    ("PATCH", "/v1/projects"),
    ("DELETE", "/v1/projects"),
    ("POST", "/v1/projects/p1"),
    ("PATCH", "/v1/projects/p1"),
    ("DELETE", "/v1/projects/p1"),
    ("POST", "/v1/projects/p1/connections/claude"),
    ("PATCH", "/v1/projects/p1/connections/claude"),
    ("GET", "/v1/managed-connections/abc/extra"),
    ("GET", "/v1/managed-connections/abc/session-credential"),
    ("GET", "/v1/managed-connectionsX"),
    ("GET", "/v1/projects/p1/connections"),
    ("GET", "/v1/hosts/h1/credentials/managed_connections"),
]


@pytest.mark.parametrize(("method", "path"), ALLOWED)
def test_allowed_requests(method: str, path: str) -> None:
    assert connections_scope_allows(method, path)


@pytest.mark.parametrize(("method", "path"), DENIED)
def test_everything_else_is_denied(method: str, path: str) -> None:
    assert not connections_scope_allows(method, path)


def _token(scope: str) -> str:
    return mint_delegated_token(
        _MACHINE_SUB,
        _COOKIE_SECRET,
        3600,
        "oidc",
        grant_id=None,
        client_id=_CLIENT_ID,
        jti="jti-scope",
        scope=scope,
    )


def _request(method: str, path: str, token: str) -> Request:
    return Request(
        {
            "type": "http",
            "method": method,
            "path": path,
            "query_string": b"",
            "headers": [(b"authorization", f"Bearer {token}".encode())],
        }
    )


@pytest.fixture(scope="module")
def accounts_client() -> TestClient:
    """An accounts-mode app whose every route reports the caller, behind the real middleware."""
    provider = UnifiedAuthProvider(
        source="accounts",
        accounts_config=AccountsConfig(_COOKIE_SECRET, 8, "http://testserver", None, 3600, 600),
    )
    # A machine principal has no account, so no generation of it is ever current.
    provider.set_account_check(lambda user_id, generation: False)

    async def caller(request: Request) -> JSONResponse:
        return JSONResponse(provider.get_user_id(request))

    async def socket_caller(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_json(provider.get_user_id(websocket))
        await websocket.close()

    methods = ["GET", "POST", "PUT", "PATCH", "DELETE"]
    app = Starlette(
        routes=[
            Route("/{path:path}", caller, methods=methods),
            WebSocketRoute("/{path:path}", socket_caller),
        ]
    )
    app.add_middleware(AccountAuthenticationMiddleware, auth_provider=provider)
    return TestClient(app)


@pytest.mark.parametrize(
    ("method", "path", "caller"),
    [(*request, _MACHINE_SUB) for request in ALLOWED] + [(*request, None) for request in DENIED],
)
def test_the_accounts_middleware_judges_the_real_method(
    accounts_client: TestClient, method: str, path: str, caller: str | None
) -> None:
    headers = {"Authorization": f"Bearer {_token(CONNECTIONS_SCOPE)}"}
    response = accounts_client.request(method, path, headers=headers)
    assert response.status_code == 200
    assert response.json() == caller


@pytest.mark.parametrize(
    ("scope", "path", "caller"),
    [
        (CONNECTIONS_SCOPE, "/v1/managed-connections", None),
        (CONNECTIONS_SCOPE, "/v1/projects/p1", None),
        (CONNECTIONS_SCOPE, "/v1/sessions/updates", None),
        ("sessions", "/v1/sessions/updates", _MACHINE_SUB),
    ],
)
def test_a_connections_token_opens_no_websocket(
    accounts_client: TestClient, scope: str, path: str, caller: str | None
) -> None:
    headers = {"Authorization": f"Bearer {_token(scope)}"}
    with accounts_client.websocket_connect(path, headers=headers) as websocket:
        assert websocket.receive_json() == caller


@pytest.mark.parametrize(("method", "path"), ALLOWED[:-1])
def test_the_auth_layer_lets_a_connections_token_manage_connections(
    method: str, path: str
) -> None:
    provider = _make_oidc_provider()
    token = _token(CONNECTIONS_SCOPE)
    assert provider._check_cookie(_request(method, path, token)) == _MACHINE_SUB


@pytest.mark.parametrize(("method", "path"), DENIED)
def test_the_auth_layer_refuses_a_connections_token_everywhere_else(
    method: str, path: str
) -> None:
    provider = _make_oidc_provider()
    assert provider._check_cookie(_request(method, path, _token(CONNECTIONS_SCOPE))) is None


def test_a_connections_token_is_checked_again_after_an_allowed_request() -> None:
    provider = _make_oidc_provider()
    token = _token(CONNECTIONS_SCOPE)
    assert provider._check_cookie(_request("GET", "/v1/projects/p1", token)) == _MACHINE_SUB
    assert provider._check_cookie(_request("DELETE", "/v1/projects/p1", token)) is None


def test_a_sessions_token_keeps_its_wider_allowlist() -> None:
    provider = _make_oidc_provider()
    token = _token("sessions")
    assert provider._check_cookie(_request("POST", "/v1/sessions", token)) == _MACHINE_SUB
    assert provider._check_cookie(_request("GET", "/v1/managed-connections", token)) is None


@pytest.mark.parametrize("scope", ["", "admin", "Connections"])
def test_an_unknown_scope_gets_the_delegated_allowlist_and_no_more(scope: str) -> None:
    provider = _make_oidc_provider()
    token = _token(scope)
    assert provider._check_cookie(_request("GET", "/v1/sessions", token)) == _MACHINE_SUB
    for path in ("/v1/managed-connections", "/v1/projects", "/auth/users"):
        assert provider._check_cookie(_request("GET", path, token)) is None


def test_config_scope_defaults_to_sessions_and_accepts_connections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure(monkeypatch)
    monkeypatch.delenv("OMNIGENT_MACHINE_SCOPE", raising=False)
    config = MachineClientConfig.from_env()
    assert config is not None and config.scope == "sessions"
    monkeypatch.setenv("OMNIGENT_MACHINE_SCOPE", "Connections")
    config = MachineClientConfig.from_env()
    assert config is not None and config.scope == CONNECTIONS_SCOPE


@pytest.mark.parametrize("scope", ["admin", "", "  "])
def test_config_refuses_an_unknown_or_blank_scope(
    monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    _configure(monkeypatch)
    monkeypatch.setenv("OMNIGENT_MACHINE_SCOPE", scope)
    with pytest.raises(RuntimeError, match="OMNIGENT_MACHINE_SCOPE"):
        MachineClientConfig.from_env()
    # With no machine client the grant is off and the scope is not read.
    _clear(monkeypatch)
    assert MachineClientConfig.from_env() is None


def test_the_token_endpoint_mints_the_configured_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OMNIGENT_MACHINE_SCOPE", CONNECTIONS_SCOPE)
    client = _client(monkeypatch)
    # The handler re-reads env at build; set the scope again after _client cleared nothing of it.
    response = client.post(
        "/oauth/token",
        data={
            "grant_type": "client_credentials",
            "client_id": _CLIENT_ID,
            "client_secret": _CLIENT_SECRET,
            "scope": "sessions",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["scope"] == CONNECTIONS_SCOPE
    claims = jwt.decode(response.json()["access_token"], _COOKIE_SECRET, algorithms=["HS256"])
    assert claims["scope"] == CONNECTIONS_SCOPE
