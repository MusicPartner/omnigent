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
from omnigent.acp_builtin_agents import COPILOT_CLI, builtin_acp_harness
from omnigent.harness_availability import (
    HARNESS_BINARY_MISSING,
    HARNESS_CLI_UNRESPONSIVE,
    HARNESS_VERSION_TOO_LOW,
    HarnessAvailability,
)
from omnigent.onboarding.fork_copilot_names import COPILOT_ACP_NAME, COPILOT_NAME, COPILOT_SDK_NAME

# One row of the overview: key, name, status, kind, description.
SetupRow = tuple[str, str, str, str, str]
# The keys that ``omnigent/cli_config.py`` opens a page by.
_ACP_ROW = "\x00acp-agent:"
_TERMINAL_ROW = "\x00acp-cli:copilot-native"
# Copilot ACP while the config has no entry for it, which would have a page of its own.
_BUILTIN_ACP_ROW = "\x00acp-cli:acp:copilot-cli"

COPILOT_LOGIN_HINT = (
    "Run `copilot login` on this host, or set a GitHub token "
    "(COPILOT_GITHUB_TOKEN / GH_TOKEN, or `omnigent setup`)."
)

# The short name standing alone, with the "GitHub" of "Copilot GitHub token".
_SHORT_NAME = re.compile(r"(?<!GitHub )\bCopilot\b(?: GitHub(?= token))?(?![-\w])")


def _config_path() -> Path:
    from omnigent.harnesses.copilot_native.bridge import copilot_home

    return copilot_home() / "config.json"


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
    return bool(copilot_cli_login_users(host))


def copilot_cli_login_users(host: str | None = None) -> list[str]:
    """Return the login names that ``copilot login`` has recorded, optionally for *host*."""
    config = _read_config()
    logged_in = config.get("loggedInUsers")
    users = [config.get("lastLoggedInUser"), *(logged_in if isinstance(logged_in, list) else [])]
    wanted = _bare_host(host) if host else ""
    names: dict[str, str] = {}
    for user in users:
        if not isinstance(user, dict):
            continue
        login = user.get("login")
        if not isinstance(login, str) or not login:
            continue
        if not wanted or _bare_host(user.get("host")) == wanted:
            names.setdefault(login.casefold(), login)
    return list(names.values())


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


def copilot_program_login() -> str | None:
    """Name what signs the Copilot program in, for the terminal and ACP, or ``None``."""
    from omnigent.onboarding.copilot_auth import COPILOT_TOKEN_ENV_VARS, copilot_github_host

    if COPILOT_TOKEN_ENV_VARS[0] in copilot_program_sign_in():
        return "GitHub token"
    host = copilot_github_host()
    if copilot_cli_login_present(host):
        return "GitHub Copilot login"
    return copilot_login_credential(host)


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


def _terminal_row() -> SetupRow:
    """Return the overview's row of GitHub Copilot's own terminal."""
    from omnigent.onboarding.fork_copilot_install import configured_terminal_state
    from omnigent.onboarding.fork_harness_state import COPILOT_CLI_KEY, key_state

    configured = configured_terminal_state()
    state, sentence = configured or key_state(COPILOT_CLI_KEY)
    if status := _short(state):
        hint = (sentence or "") if configured else _in_setup(COPILOT_CLI_KEY, state, sentence)
        return (_TERMINAL_ROW, COPILOT_NAME, status, "missing", hint)
    login = copilot_program_login()
    if login is None:
        hint = "Run `copilot login` on this machine."
        return (_TERMINAL_ROW, COPILOT_NAME, "Not signed in", "warn", hint)
    return (_TERMINAL_ROW, COPILOT_NAME, login, "ready", "")


def _in_setup(key: str, state: HarnessAvailability, sentence: str | None) -> str:
    """*sentence* for a person who is in ``omni setup``: a missing program's install command."""
    from omnigent.onboarding.fork_harness_state import named_command
    from omnigent.onboarding.harness_install import harness_install_display

    if state != HARNESS_BINARY_MISSING or named_command(key):
        return sentence or ""
    return f"Install with `{harness_install_display(key)}`"


def _short(state: HarnessAvailability) -> str | None:
    """Return the overview's words for what is wrong with a program, ``None`` for nothing."""
    if state is True:
        return None
    words: dict[object, str] = {
        HARNESS_BINARY_MISSING: "Not installed",
        HARNESS_VERSION_TOO_LOW: "Needs upgrade",
        HARNESS_CLI_UNRESPONSIVE: "Not responding",
    }
    return words.get(state, "Cannot start")


def named_setup_rows(rows: list[SetupRow]) -> list[SetupRow]:
    """The setup overview with the common names, states and sentences of the harnesses.

    On Windows, the row of a harness that cannot run there in any form says so, and no row names
    an install command that needs another system.
    """
    from rich.markup import escape

    from omnigent.native.windows_harness_gate import (
        harness_unavailable_reason,
        no_form_reason,
        windows_install_hint,
    )
    from omnigent.onboarding.fork_acp_readiness import acp_start
    from omnigent.onboarding.fork_harness_state import COPILOT_CLI_KEY, key_state
    from omnigent.onboarding.harness_install import COPILOT_KEY, CURSOR_KEY

    listed = {key.removeprefix(_ACP_ROW) for key, *_ in rows if key.startswith(_ACP_ROW)}
    shown: list[SetupRow] = []
    for key, name, status, kind, hint in rows:
        if refusal := no_form_reason(key.removeprefix("\x00")):
            shown.append((key, name, "Not supported on Windows", "missing", refusal))
            continue
        if key == CURSOR_KEY and harness_unavailable_reason("cursor-native"):
            shown.append((key, name, *_cursor_sdk_state()))
            continue
        if key == COPILOT_KEY:
            row, title, login, ready, sentence = _terminal_row()
            shown.append((row, title, login, ready, escape(sentence)))
            if COPILOT_CLI.slug not in listed:
                # It runs the program of the terminal, with the same sign-in.
                acp = (_BUILTIN_ACP_ROW, COPILOT_ACP_NAME, login, ready, escape(sentence))
                shown.append(acp)
            name = COPILOT_SDK_NAME
        agent = f"acp:{key.removeprefix(_ACP_ROW)}" if key.startswith(_ACP_ROW) else None
        if builtin_acp_harness(agent):
            start = acp_start(str(agent))
            if short := _short(start.state):
                reason = start.reason or ""
                if reason == key_state(COPILOT_CLI_KEY)[1]:
                    reason = _in_setup(COPILOT_CLI_KEY, start.state, reason)
                status, kind, hint = short, "missing", f"{escape(reason)} {hint}"
        elif kind == "missing" and not _names_leftover_sdk(key):
            state, reason = key_state(key)
            if reason:
                status = _short(state) or status
                # The row of the SDK already names the command, which is no program's.
                hint = hint if key == COPILOT_KEY else escape(_in_setup(key, state, reason))
        install_key = key.removeprefix("\x00").removeprefix("acp-cli:")
        if own := windows_install_hint(install_key, hint):
            hint = escape(own)
        shown.append((key, name, status, kind, hint))
    return shown


def _cursor_sdk_state() -> tuple[str, str, str]:
    """Status, kind and hint of Cursor without a terminal, where its terminal cannot run."""
    from rich.markup import escape

    from omnigent.onboarding.cursor_auth import (
        CURSOR_EXTRA,
        cursor_api_key_configured,
        cursor_sdk_installed,
    )
    from omnigent.onboarding.extra_install import extra_install_display

    if not cursor_sdk_installed():
        command = extra_install_display(CURSOR_EXTRA)
        return "Not installed", "missing", escape(f"Install with `{command}`")
    if cursor_api_key_configured() or os.environ.get("CURSOR_API_KEY"):
        return "SDK ready", "ready", ""
    return "Not configured", "warn", "Open to add an API key."


def _names_leftover_sdk(key: str) -> bool:
    """Whether *key* is Copilot without a terminal, whose row names a leftover SDK to remove."""
    from omnigent.onboarding.copilot_sdk_distribution import copilot_legacy_sdk_installed
    from omnigent.onboarding.harness_install import COPILOT_KEY

    return key == COPILOT_KEY and copilot_legacy_sdk_installed()


def show_copilot_program(terminal: bool) -> None:
    """Print the page of GitHub Copilot in ``omni setup``: its own *terminal*, or over ACP."""
    from rich.markup import escape

    from omnigent.onboarding.interactive import console

    _, name, status, kind, sentence = _terminal_row()
    name = name if terminal else COPILOT_ACP_NAME
    console.print(f"\n  [bold]{name}[/bold]")
    console.print(f"    {'✓' if kind == 'ready' else '✗'} {escape(status)}")
    if sentence:
        console.print(f"    {escape(sentence)}")
    console.print("    Launch with: [bold]omnigent copilot[/bold]\n" if terminal else "")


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
        from omnigent.onboarding.copilot_auth import (
            COPILOT_BACKEND_PROVIDER,
            copilot_backend,
            copilot_sdk_installed,
        )
        from omnigent.onboarding.harness_readiness import COPILOT_KEY

        if canonical != COPILOT_KEY:
            return result
        if not copilot_sdk_installed():
            return HARNESS_BINARY_MISSING
        # A selected provider is what launches, so a sign-in can't stand in for it.
        if copilot_backend() == COPILOT_BACKEND_PROVIDER:
            return result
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
TOKEN_LIKE = re.compile(r"\b(?:gh[opsur]_|github_pat_)[A-Za-z0-9_]+|\bBearer\s+\S+", re.IGNORECASE)
_MAX_DETAIL = 200
_logger = logging.getLogger(__name__)


def redact_token_text(text: object) -> str:
    """Shorten an error for the UI and drop anything shaped like a GitHub token."""
    return TOKEN_LIKE.sub("[redacted]", str(text))[:_MAX_DETAIL]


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
