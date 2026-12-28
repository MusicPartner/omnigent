"""Copilot CLI login as a credential for the ``copilot`` harness (fork feature).

Upstream candidate: with no GitHub token, the SDK already signs in as the user
who ran ``copilot login``; this module teaches readiness and the launch error
about that login, and retries a stale login once with the ``gh`` token.
Detection reads key names and login/host labels from the CLI's ``config.json``;
token values live in the OS credential store and are never read.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from omnigent._platform import IS_WINDOWS
from omnigent.onboarding.fork_copilot_names import COPILOT_NAME

COPILOT_LOGIN_HINT = (
    "Run `copilot login` on this host, or set a GitHub token "
    "(COPILOT_GITHUB_TOKEN / GH_TOKEN, or `omnigent setup`)."
)

# The short name standing alone, with the "GitHub" of "Copilot GitHub token".
_SHORT_NAME = re.compile(r"(?<!GitHub )\bCopilot\b(?: GitHub(?= token))?(?![-\w])")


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


def copilot_program_sign_in() -> dict[str, str]:
    """The variables that sign the Copilot program in with omnigent's ``copilot:`` settings.

    For the terminal and ACP, in the order that Copilot without a terminal has from upstream: a
    stored token, then a token variable of this host, then the program's own sign-in. The
    configured host goes with each of them, since a token must not reach another host.
    """
    from omnigent.onboarding.copilot_auth import (
        COPILOT_HOST_ENV_VAR,
        COPILOT_TOKEN_ENV_VARS,
        copilot_github_host,
        resolve_copilot_github_token,
    )

    env: dict[str, str] = {}
    if host := copilot_github_host() or os.environ.get(COPILOT_HOST_ENV_VAR):
        env[COPILOT_HOST_ENV_VAR] = host
    if token := resolve_copilot_github_token():
        env[COPILOT_TOKEN_ENV_VARS[0]] = token  # the program reads this one first
    return env


def copilot_login_credential(host: str | None = None) -> str | None:
    """Name the login that makes Copilot usable without a token, or ``None``.

    Mirrors runtime readiness: a ``gh auth login`` token or, on Windows, a
    ``copilot login`` session. Used by ``omnigent setup`` for the Copilot row.
    """
    from omnigent.onboarding.copilot_auth import gh_cli_github_token

    if IS_WINDOWS and copilot_cli_login_present(host):
        return "GitHub Copilot login"
    if gh_cli_github_token(host) is not None:
        return "GitHub CLI login"
    return None


def copilot_setup_row(config: dict[str, object]) -> tuple[str, str, str, str, str] | None:
    """The setup overview row for a leftover SDK 1.x or a CLI login; ``None`` for any other state.

    :param config: The loaded global config.
    :returns: ``(key, name, status, state, description)``.
    """
    from omnigent.onboarding.copilot_auth import copilot_github_host, copilot_sdk_installed
    from omnigent.onboarding.copilot_sdk_distribution import (
        COPILOT_LEGACY_DISTRIBUTION,
        copilot_legacy_sdk_installed,
    )
    from omnigent.onboarding.harness_install import COPILOT_KEY

    if not copilot_sdk_installed():
        if not copilot_legacy_sdk_installed():
            return None
        # A leftover legacy package makes the extra install a no-op, so say what to remove.
        hint = f"Run `pip uninstall {COPILOT_LEGACY_DISTRIBUTION}`, then reinstall"
        return (COPILOT_KEY, "Copilot", "Not installed", "missing", hint)
    login_credential = copilot_login_credential(copilot_github_host(config))
    if login_credential is None:
        return None
    return (COPILOT_KEY, "Copilot", login_credential, "ready", "")


def named_setup_rows(
    rows: list[tuple[str, str, str, str, str]],
) -> list[tuple[str, str, str, str, str]]:
    """The setup overview's rows with GitHub Copilot under its full name."""
    from omnigent.onboarding.harness_install import COPILOT_KEY

    return [
        (key, COPILOT_NAME if key == COPILOT_KEY else name, status, state, description)
        for key, name, status, state, description in rows
    ]


def named_setup_texts(header: str, status: str | None) -> tuple[str, str | None]:
    """A Copilot setup page's header and status line, with the product under its full name.

    Only the first mention changes, so a provider the person named "Copilot" stays.
    """
    if status is not None:
        status = _SHORT_NAME.sub(COPILOT_NAME, status, count=1)
    return _SHORT_NAME.sub(COPILOT_NAME, header, count=1), status


def _configured_host() -> str | None:
    from omnigent.onboarding.copilot_auth import copilot_github_host

    return copilot_github_host()


def wrap_harness_availability(
    original: Callable[[str], Any],
) -> Callable[[str], Any]:
    """Report Copilot ready when no token resolves but the CLI has a login.

    Readiness also requires the ``microsoft-copilot-sdk`` package: with a credential but no
    SDK the harness was advertised as ready and every session failed at start.
    """

    @functools.wraps(original)
    def wrapper(canonical: str) -> Any:
        result = original(canonical)
        if not IS_WINDOWS:
            return result
        from omnigent.harness_availability import HARNESS_BINARY_MISSING
        from omnigent.model_routes import sign_in_adapter
        from omnigent.onboarding.copilot_auth import copilot_sdk_installed
        from omnigent.onboarding.harness_readiness import COPILOT_KEY

        if canonical != COPILOT_KEY:
            return result
        if not copilot_sdk_installed():
            return HARNESS_BINARY_MISSING
        sign_in = sign_in_adapter("copilot")
        if result is not True and sign_in is not None and sign_in.present(host=_configured_host()):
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


# Only an explicit refusal retries with another identity, never e.g. "token limit".
_AUTH_FAILURE = re.compile(
    r"\b(?:401|403)\b|unauthori[sz]ed|forbidden|not authenticated|bad credentials|"
    r"not signed in|authentication (?:failed|required)",
    re.IGNORECASE,
)
_TOKEN_LIKE = re.compile(
    r"\b(?:gh[opsur]_|github_pat_)[A-Za-z0-9_]+|\bBearer\s+\S+", re.IGNORECASE
)
_MAX_DETAIL = 200
_logger = logging.getLogger(__name__)


def is_auth_failure(text: str) -> bool:
    """Whether *text* is an explicit refusal of a sign-in."""
    return _AUTH_FAILURE.search(text) is not None


def redact_token_text(text: object) -> str:
    """Shorten an error for the UI and drop anything shaped like a GitHub token."""
    return _TOKEN_LIKE.sub("[redacted]", str(text))[:_MAX_DETAIL]


def copilot_cli_login_user(host: str | None = None) -> str | None:
    """Return the login name ``copilot login`` last used, or ``None``.

    With *host*, only a login on that GitHub host counts.
    """
    user = _read_config().get("lastLoggedInUser")
    if not isinstance(user, dict):
        return None
    if host is not None and _bare_host(user.get("host")) != _bare_host(host):
        return None
    login = user.get("login")
    return login if isinstance(login, str) and login else None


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
            # A managed connection or gateway session does not sign in to GitHub Copilot.
            if (
                not IS_WINDOWS
                or getattr(self, "_github_token", None)
                or getattr(self, "_managed_provider", None)
                or getattr(self, "_provider", None)
                or getattr(self, "_gateway", None)
            ):
                raise
            host = getattr(self, "_github_host", None)
            if not copilot_cli_login_present(host):
                if not _AUTH_FAILURE.search(str(exc)):
                    raise
                raise RuntimeError(
                    f"GitHub Copilot is not signed in ({redact_token_text(exc)}). "
                    f"{COPILOT_LOGIN_HINT}"
                ) from exc
            # The ``copilot login`` entry may be expired or revoked; a ``gh`` token can still work.
            if not _AUTH_FAILURE.search(str(exc)):
                raise
            # gh runs as a subprocess; keep it off the host's event loop.
            fallback = await asyncio.to_thread(_gh_cli_token, host)
            if not fallback:
                raise
            _logger.info("Copilot refused the copilot login session; retrying with the gh token")
            self._github_token = fallback
            try:
                await original(self, *args, **kwargs)
            except Exception as retry_exc:
                self._github_token = None
                raise RuntimeError(
                    "GitHub Copilot sign-in failed with the `copilot login` session "
                    f"({redact_token_text(exc)}) and with the gh CLI token "
                    f"({redact_token_text(retry_exc)}). {COPILOT_LOGIN_HINT}"
                ) from retry_exc

    return wrapper
