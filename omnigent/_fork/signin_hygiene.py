"""Web sign-in hygiene rules for harness login and logout routes.

Sign-in links shown in the web UI must point at the vendor, and a logout must
come from the signed-in user's browser, not from an agent tool or scheduled run.
"""

from __future__ import annotations

from urllib.parse import urlparse

import jwt
from fastapi import HTTPException, Request

from omnigent.server.auth import AuthProvider, UnifiedAuthProvider

# Registrable domains a vendor sign-in page may live on (subdomains included).
VENDOR_SIGNIN_DOMAINS: dict[str, tuple[str, ...]] = {
    "codex": ("openai.com", "chatgpt.com"),
    "copilot": ("github.com", "ghe.com"),
}


def is_vendor_signin_url(harness: str, url: str) -> bool:
    """Return whether *url* is an https link to a host of *harness*'s vendor.

    :param harness: Canonical harness key, e.g. ``"codex"``.
    :param url: Link a host reported, e.g. ``"https://auth.openai.com/codex/device"``.
    """
    domains = VENDOR_SIGNIN_DOMAINS.get(harness)
    if domains is None:
        return False
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
        parsed.port  # noqa: B018 - raises ValueError on a malformed port
    except ValueError:
        return False
    if parsed.scheme != "https" or not hostname or parsed.username or parsed.password:
        return False
    return any(hostname == domain or hostname.endswith("." + domain) for domain in domains)


def require_ui_session(request: Request, auth_provider: AuthProvider | None) -> None:
    """Refuse a request that did not carry the browser session cookie.

    Agent tools and scheduled runs call the server with a bearer token; only the
    user's UI sends the cookie. Servers without a session cookie (header or
    local single-user mode) cannot tell the two apart and are unaffected.

    :raises HTTPException: 403 when a cookie is expected but absent, or holds another token.
    """
    if not isinstance(auth_provider, UnifiedAuthProvider):
        return
    cookie_name = auth_provider.session_cookie_name
    if cookie_name and not _is_browser_session(request.cookies.get(cookie_name)):
        raise HTTPException(
            status_code=403,
            detail="this must be done by the user in the web UI",
        )


def _is_browser_session(token: str | None) -> bool:
    """Whether *token* can be a browser's session, not one minted for a program.

    Its claims only narrow who is let in: ``require_user`` verifies this same cookie. An app's
    renewed session carries ``grant_id``, so a login's token passes, new or renewed.
    """
    from omnigent.server.routes.runner_tunnel import _MANAGED_RUNNER_TOKEN_TTL_S

    try:
        claims = jwt.decode(token or "", options={"verify_signature": False})
        lifetime = claims["exp"] - claims["iat"]
    except (jwt.InvalidTokenError, KeyError, TypeError):
        return False
    return "scope" not in claims and lifetime > _MANAGED_RUNNER_TOKEN_TTL_S
