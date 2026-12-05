"""Copilot CLI login as a credential for the ``copilot`` harness (fork feature).

Upstream candidate: with no GitHub token, the SDK already signs in as the user
who ran ``copilot login``; this module teaches readiness and the launch error
about that login, and retries a stale login once with the ``gh`` token.
Detection reads key names and login/host labels from the CLI's ``config.json``;
token values live in the OS credential store and are never read.
"""

from __future__ import annotations

import functools
import json
import os
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from omnigent._platform import IS_WINDOWS

COPILOT_LOGIN_HINT = (
    "Run `copilot login` on this host, or set a GitHub token "
    "(COPILOT_GITHUB_TOKEN / GH_TOKEN, or `omnigent setup`)."
)


def _config_path() -> Path:
    home = os.environ.get("COPILOT_HOME")
    return (Path(home) if home else Path.home() / ".copilot") / "config.json"


def _read_config() -> dict[str, Any]:
    try:
        text = _config_path().read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    # The CLI writes ``//`` comment lines above the JSON body.
    body = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//"))
    try:
        data = json.loads(body)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _bare_host(host: object) -> str:
    text = host.strip() if isinstance(host, str) else ""
    return text.removeprefix("https://").removeprefix("http://").rstrip("/").lower()


def copilot_cli_login_present(host: str | None = None) -> bool:
    """Return whether ``copilot login`` has recorded a user, optionally for *host*."""
    config = _read_config()
    logged_in = config.get("loggedInUsers")
    users = [config.get("lastLoggedInUser"), *(logged_in if isinstance(logged_in, list) else [])]
    wanted = _bare_host(host) if host else ""
    for user in users:
        if not isinstance(user, dict) or not user.get("login"):
            continue
        if not wanted or _bare_host(user.get("host")) == wanted:
            return True
    return False


def _configured_host() -> str | None:
    from omnigent.onboarding.copilot_auth import copilot_github_host

    return copilot_github_host()


def wrap_harness_availability(
    original: Callable[[str], Any],
) -> Callable[[str], Any]:
    """Report Copilot ready when no token resolves but the CLI has a login."""

    @functools.wraps(original)
    def wrapper(canonical: str) -> Any:
        result = original(canonical)
        if result is True or not IS_WINDOWS:
            return result
        from omnigent.onboarding.harness_readiness import COPILOT_KEY

        if canonical == COPILOT_KEY and copilot_cli_login_present(_configured_host()):
            return True
        return result

    return wrapper


def wrap_ambient_github_token(
    original: Callable[..., str | None],
) -> Callable[..., str | None]:
    """Prefer a ``copilot login`` session over the ``gh`` CLI token, as the Copilot CLI does.

    A ``gh`` token from an account or app without Copilot access is rejected with 403,
    while the CLI's own login works. Token environment variables still win.
    """

    @functools.wraps(original)
    def wrapper(host: str | None = None) -> str | None:
        if IS_WINDOWS:
            from omnigent.inner.copilot_executor import (
                GITHUB_TOKEN_ENV_VARS,
                _configured_github_host,
            )

            if not any(os.environ.get(var) for var in GITHUB_TOKEN_ENV_VARS):
                login_host = host if host is not None else _configured_github_host()
                if copilot_cli_login_present(login_host or "github.com"):
                    return None
        return original(host)

    return wrapper


_AUTH_FAILURE = re.compile(
    r"\b(?:401|403)\b|unauthori[sz]ed|not authori[sz]ed|authenticat|sign(?:ed)? in|"
    r"log(?:ged)? ?in|credential|token",
    re.IGNORECASE,
)


def _gh_cli_token(host: str | None) -> str | None:
    from omnigent.inner.copilot_executor import _configured_github_host
    from omnigent.onboarding.copilot_auth import gh_cli_github_token

    return gh_cli_github_token(host if host is not None else _configured_github_host())


def wrap_ensure_session(
    original: Callable[..., Awaitable[None]],
) -> Callable[..., Awaitable[None]]:
    """Explain a failed token-less start; retry once with ``gh`` when a stale login was used."""

    @functools.wraps(original)
    async def wrapper(self: Any, *args: Any, **kwargs: Any) -> None:
        try:
            await original(self, *args, **kwargs)
        except ImportError:
            raise
        except Exception as exc:
            if not IS_WINDOWS or getattr(self, "_github_token", None):
                raise
            host = getattr(self, "_github_host", None)
            if not copilot_cli_login_present(host):
                raise RuntimeError(
                    f"GitHub Copilot is not signed in ({exc}). {COPILOT_LOGIN_HINT}"
                ) from exc
            # The ``copilot login`` entry may be expired or revoked; a ``gh`` token can still work.
            fallback = _gh_cli_token(host) if _AUTH_FAILURE.search(str(exc)) else None
            if not fallback:
                raise
            self._github_token = fallback
            try:
                await original(self, *args, **kwargs)
            except Exception as retry_exc:
                self._github_token = None
                raise RuntimeError(
                    f"GitHub Copilot sign-in failed with the `copilot login` session ({exc}) "
                    f"and with the gh CLI token ({retry_exc}). {COPILOT_LOGIN_HINT}"
                ) from retry_exc

    return wrapper
