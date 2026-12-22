"""The ``connections`` token scope: manage connections and bindings, never run sessions."""

from __future__ import annotations

import jwt
import pytest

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
    _req,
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
    ("DELETE", "/v1/projects/p1"),
    ("POST", "/v1/projects/p1/connections/claude"),
    ("GET", "/v1/managed-connections/abc/extra"),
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


def _request(method: str, path: str, token: str):
    request = _req(path, bearer=token)
    request.method = method
    return request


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


def test_a_websocket_handshake_is_judged_as_a_read() -> None:
    provider = _make_oidc_provider()
    token = _token(CONNECTIONS_SCOPE)
    for path, user in (("/v1/projects/p1", _MACHINE_SUB), ("/v1/sessions/s1/stream", None)):
        request = _req(path, bearer=token)
        del request.method
        assert provider._check_cookie(request) == user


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


def test_config_refuses_an_unknown_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(monkeypatch)
    monkeypatch.setenv("OMNIGENT_MACHINE_SCOPE", "admin")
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
