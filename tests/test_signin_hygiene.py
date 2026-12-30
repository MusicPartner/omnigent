"""Web sign-in hygiene: vendor-only links, no logged codes, 5-minute flows, UI-only logout."""

from __future__ import annotations

import ast
import time
from pathlib import Path
from types import SimpleNamespace

import jwt
import pytest
from fastapi import HTTPException

import omnigent
from omnigent._fork.signin_hygiene import is_vendor_signin_url, require_ui_session
from omnigent.host import connect
from omnigent.host.frames import HARNESS_LOGIN_TIMEOUT_S
from omnigent.server.auth import UnifiedAuthProvider

_SOURCE_ROOT = Path(omnigent.__file__).resolve().parent


@pytest.mark.parametrize(
    "url",
    [
        "https://auth.openai.com/codex/device",
        "https://chatgpt.com/device",
        "https://OpenAI.com/x",
    ],
)
def test_vendor_signin_url_accepts_vendor_hosts_over_https(url: str) -> None:
    assert is_vendor_signin_url("codex", url)


@pytest.mark.parametrize(
    "url",
    [
        "http://auth.openai.com/device",
        "javascript:alert(1)",
        "https://evil.example/device",
        "https://openai.com.evil.example/device",
        "https://notopenai.com/device",
        "https://user:pw@auth.openai.com/device",
        "https://auth.openai.com@evil.example/device",
        "https://auth.openai.com:bad/device",
        "//auth.openai.com/device",
        "",
    ],
)
def test_vendor_signin_url_rejects_other_hosts_schemes_and_userinfo(url: str) -> None:
    assert not is_vendor_signin_url("codex", url)


def test_vendor_signin_url_rejects_unknown_harness() -> None:
    assert not is_vendor_signin_url("claude", "https://auth.openai.com/device")


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://github.com/login/device", True),
        ("https://tenant.ghe.com/login/device", True),
        ("http://github.com/login/device", False),
        ("https://github.com.evil.example/login/device", False),
        ("https://auth.openai.com/codex/device", False),
    ],
)
def test_copilot_signs_in_on_github_only(url: str, allowed: bool) -> None:
    assert is_vendor_signin_url("copilot", url) is allowed


def test_login_flow_expires_after_five_minutes() -> None:
    assert HARNESS_LOGIN_TIMEOUT_S == 300.0
    assert connect.HARNESS_LOGIN_COMPLETION_TIMEOUT_S == HARNESS_LOGIN_TIMEOUT_S


@pytest.fixture
def cookie_provider(monkeypatch: pytest.MonkeyPatch) -> UnifiedAuthProvider:
    monkeypatch.setattr(UnifiedAuthProvider, "session_cookie_name", property(lambda _: "ap_test"))
    return UnifiedAuthProvider(source="header", local_single_user=False)


def _request(cookies: dict[str, str], bearer: bool = False) -> SimpleNamespace:
    headers = {"Authorization": "Bearer runner-token"} if bearer else {}
    return SimpleNamespace(cookies=cookies, headers=headers)


def test_logout_refuses_bearer_request_without_session_cookie(
    cookie_provider: UnifiedAuthProvider,
) -> None:
    with pytest.raises(HTTPException) as refused:
        require_ui_session(_request({}, bearer=True), cookie_provider)  # type: ignore[arg-type]
    assert refused.value.status_code == 403


def _token(lifetime_s: int, **claims: str) -> str:
    now = int(time.time())
    return jwt.encode({"iat": now, "exp": now + lifetime_s, **claims}, b"k" * 32, "HS256")


def test_logout_allows_request_with_session_cookie(cookie_provider: UnifiedAuthProvider) -> None:
    require_ui_session(_request({"ap_test": _token(3600)}), cookie_provider)  # type: ignore[arg-type]


def test_logout_allows_the_session_an_app_renewed(cookie_provider: UnifiedAuthProvider) -> None:
    # Desktop and mobile apps renew from a login grant, which keeps ``grant_id`` in the cookie.
    token = _token(3600, grant_id="grant-1")
    require_ui_session(_request({"ap_test": token}), cookie_provider)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("lifetime_s", "claims"),
    [
        (3600, {"grant_id": "grant-1", "scope": "sessions"}),
        (3600, {"scope": "sessions"}),
        # A runner's token carries neither claim, but lasts half an hour.
        (1800, {}),
        (None, {}),
    ],
    ids=["device-grant", "machine", "runner", "not-a-token"],
)
def test_logout_refuses_another_token_sent_as_the_session_cookie(
    cookie_provider: UnifiedAuthProvider, lifetime_s: int | None, claims: dict[str, str]
) -> None:
    token = "not a token" if lifetime_s is None else _token(lifetime_s, **claims)
    with pytest.raises(HTTPException) as refused:
        require_ui_session(_request({"ap_test": token}), cookie_provider)  # type: ignore[arg-type]
    assert refused.value.status_code == 403


def test_logout_guard_ignores_servers_without_a_session_cookie() -> None:
    header_mode = UnifiedAuthProvider(source="header", local_single_user=False)
    require_ui_session(_request({}), header_mode)  # type: ignore[arg-type]
    require_ui_session(_request({}), None)  # type: ignore[arg-type]


_SECRET_NAMES = {"user_code", "userCode", "secret", "api_key", "token", "verification_url"}
_LOGGING_FILES = (
    "onboarding/copilot_account_change.py",
    "onboarding/harness_login.py",
    "host/connect.py",
    "server/routes/hosts.py",
    "server/routes/host_tunnel.py",
)


def _logged_secret_names(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        is_log_call = (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in {"_logger", "logger", "logging"}
        )
        if not is_log_call:
            continue
        for argument in ast.walk(node):
            name = argument.id if isinstance(argument, ast.Name) else None
            attribute = argument.attr if isinstance(argument, ast.Attribute) else None
            found |= {n for n in (name, attribute) if n in _SECRET_NAMES}
    return found


@pytest.mark.parametrize("relative", _LOGGING_FILES)
def test_sign_in_codes_and_keys_are_never_passed_to_a_logger(relative: str) -> None:
    assert _logged_secret_names(_SOURCE_ROOT / relative) == set()
