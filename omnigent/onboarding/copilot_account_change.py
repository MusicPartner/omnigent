"""Sign GitHub Copilot in and out, and store its token, for Settings (fork feature).

The sign-in and the sign-out are the ones of Copilot's own runtime, so it keeps the account
where the ``copilot`` program looks for it. Omnigent never sees that token. A token that a
person types in Settings goes where ``omni setup`` puts it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
from collections.abc import AsyncIterator
from typing import Any

from omnigent.onboarding.copilot_cli_login import _TOKEN_LIKE, redact_token_text
from omnigent.onboarding.harness_login import CodexDeviceLogin

_BY_HAND = "Run `copilot login` in a terminal on this machine instead."
# Each ends before the wait of the host or the server around it, so its own text is shown.
_START_TIMEOUT_S = 18.0
_CANCEL_TIMEOUT_S = 3.0
_LOGOUT_TIMEOUT_S = 25.0
_CALL_TIMEOUT_S = 15.0
_TOKEN_CHECK_TIMEOUT_S = 10.0
_USER_CODE = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4}\b")


def _reason(error: object) -> str:
    """What the runtime said, without a token or a one-time code."""
    # The code goes first: shortening the text could leave half of one.
    text = redact_token_text(_USER_CODE.sub("[redacted]", str(error))).strip().rstrip(".")
    return text or "GitHub Copilot gave no reason"


class _NoSecrets(logging.Filter):
    """Keep tokens and one-time codes out of what the SDK logs.

    It logs a failed call with its error, and each line that the runtime writes to stderr.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        text = record.getMessage()
        if record.exc_info:
            text += "\n" + logging.Formatter().formatException(record.exc_info)
        clean = _USER_CODE.sub("[redacted]", _TOKEN_LIKE.sub("[redacted]", text))
        if clean != text:
            record.msg, record.args = clean, ()
            record.exc_info = record.exc_text = None
        return True


for _name in ("copilot._jsonrpc", "copilot.client"):
    logging.getLogger(_name).addFilter(_NoSecrets())


@contextlib.asynccontextmanager
async def _within(seconds: float, advice: str = "") -> AsyncIterator[None]:
    """Limit the time, and turn each failure into a text that a person may see."""
    first_start = False
    try:
        first_start = not _runtime_is_here()
        async with asyncio.timeout(seconds):
            yield
    except TimeoutError:
        reason = "GitHub Copilot did not answer in time"
        if first_start:
            # The download goes on in its thread, so a later try finds the runtime.
            reason = "GitHub Copilot downloads its runtime at its first start"
            advice = "Try again in a few minutes."
    except Exception as exc:
        reason = _reason(exc)
    else:
        return
    # Without the first error, whose text could hold a secret.
    raise RuntimeError(f"{reason}. {advice}".strip()) from None


def _runtime_is_here() -> bool:
    from omnigent.onboarding.fork_copilot_install import copilot_sdk_is_installed

    return bool(_session_env().get("COPILOT_CLI_PATH")) or copilot_sdk_is_installed()


def _session_env() -> dict[str, str]:
    """The environment that Copilot's sessions on this host start with, not the host's own."""
    from omnigent.host.connect import _build_runner_env
    from omnigent.runtime.launch_contributions import agent_process_env

    runner_env = _build_runner_env(
        os.environ, server_url="", runner_id="", binding_token="", workspace="", parent_pid=0
    )
    return agent_process_env("copilot", runner_env)


def _host_url() -> str:
    from omnigent.inner.copilot_executor import _configured_github_host

    host = _configured_github_host() or "github.com"
    return host if "://" in host else f"https://{host}"


async def _start_client() -> Any:
    """Start Copilot's runtime with its own sign-in only.

    A token variable would go before that sign-in, and could not be signed out.
    """
    from omnigent.onboarding.copilot_auth import (
        COPILOT_HOST_ENV_VAR,
        COPILOT_TOKEN_ENV_VARS,
        copilot_sdk_installed,
    )

    if not copilot_sdk_installed():
        raise RuntimeError("GitHub Copilot (SDK) is not installed")
    from copilot import CopilotClient, RuntimeConnection

    from omnigent.inner.copilot_cli_agent import COPILOT_PRIVACY_ENV
    from omnigent.inner.copilot_executor import _configured_github_host, _safe_stop

    env = _session_env()
    for name in (*COPILOT_TOKEN_ENV_VARS, COPILOT_HOST_ENV_VAR):
        env.pop(name, None)
    env.update(COPILOT_PRIVACY_ENV, COPILOT_AUTO_UPDATE="false")
    if host := _configured_github_host():
        env[COPILOT_HOST_ENV_VAR] = host
    # Constructing the client may download the runtime, so keep it off the loop.
    client = await asyncio.to_thread(
        CopilotClient,
        mode="coding-agent",
        runtime=RuntimeConnection.for_spawned_stdio(env=env),
        github={"token": None},
        observability={"log_level": "error"},
    )
    try:
        await client.start()
    except BaseException:
        await _safe_stop(client)
        raise
    return client


class CopilotLoginSession:
    """One sign-in with a one-time code, with the interface of ``CodexLoginSession``.

    The SDK has no public call for it yet, so this sends the runtime's own ones by name. Where one
    is missing or answers in another way, the person is told the command to run.
    """

    def __init__(self) -> None:
        self._client: Any = None

    @property
    def pid(self) -> int | None:
        """The runtime's process, which the host counts as its own."""
        for name in ("_cli_process", "_process"):
            pid = getattr(getattr(self._client, name, None), "pid", None)
            if isinstance(pid, int):
                return pid
        return None

    async def start(self) -> CodexDeviceLogin:
        """Ask GitHub for a one-time code."""
        async with _within(_START_TIMEOUT_S, _BY_HAND):
            self._client = await _start_client()
            begun = await self._call("begin", {"host": _host_url()}, timeout=_CALL_TIMEOUT_S)
            step = _dict(begun.get("step"))
            flow, url = begun.get("flowId"), step.get("verificationUri")
            code = step.get("userCode")
            if step.get("kind") != "device-code" or not (flow and url and code):
                raise RuntimeError("GitHub Copilot returned no one-time code")
        return CodexDeviceLogin(flow, url, code)

    async def wait_completed(self, login_id: str) -> tuple[bool, str | None]:
        """Wait until the person entered the code; return whether it worked, and else why."""
        try:
            step = await self._call("advance", {"flowId": login_id})
        except Exception as exc:
            # The host would log it with its text.
            return False, f"{_reason(exc)}. {_BY_HAND}"
        kind, message = step.get("kind"), step.get("message")
        status = _dict(step.get("result")).get("status")
        if status == "needs-plaintext-consent":
            # A person decides that, so the flow ends without an answer and nothing is kept.
            with contextlib.suppress(Exception):
                await self.cancel(login_id)
            return False, f"This machine has no safe place for the sign-in. {_BY_HAND}"
        if kind == "completed" and status == "completed":
            return True, None
        if kind == "completed" and status == "declined":
            return False, "GitHub did not sign the account in"
        if kind == "error" and message:
            return False, _reason(message)
        return False, f"GitHub Copilot did not say whether it is signed in. {_BY_HAND}"

    async def cancel(self, login_id: str) -> None:
        """Withdraw the code."""
        async with _within(_CANCEL_TIMEOUT_S):
            await self._call("cancel", {"flowId": login_id})

    async def close(self) -> None:
        """Stop the runtime, which ends a sign-in that still waits."""
        from omnigent.inner.copilot_executor import _safe_stop

        client, self._client = self._client, None
        if client is not None:
            with contextlib.suppress(Exception):
                await _safe_stop(client)

    async def _call(self, name: str, params: dict[str, Any], **options: Any) -> dict[str, Any]:
        rpc = self._client.rpc.account._client
        return _dict(await rpc.request(f"account.deviceCodeLogin.{name}", params, **options))


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


async def copilot_logout() -> str | None:
    """End the account that Copilot's own sign-in uses now; return what stays signed in.

    A stored token and a token variable stay, and so does the sign-in of another program. The
    text also says so where Copilot had no sign-in to end.

    :raises RuntimeError: The sign-out failed, with the reason.
    """
    from omnigent.inner.copilot_executor import _safe_stop

    async with _within(_LOGOUT_TIMEOUT_S):
        client = await _start_client()
        try:
            from copilot.rpc import AccountLogoutRequest

            account = client.rpc.account
            used = (await account.get_current_auth(timeout=_CALL_TIMEOUT_S)).auth_info
            if used is None or used.type != "user":
                # No failure, so that a person who switches the account comes to the sign-in.
                stays = await asyncio.to_thread(_staying, used) or ""
                return f"GitHub Copilot had no sign-in of its own to end. {stays}".strip()
            request = AccountLogoutRequest(auth_info=used)
            ended = await account.logout(request, timeout=_CALL_TIMEOUT_S)
            left = None
            # The account is signed out already, so a failure here is none of the sign-out.
            with contextlib.suppress(Exception):
                left = (await account.get_current_auth(timeout=_CALL_TIMEOUT_S)).auth_info
            if _identity(left) == _identity(used):
                raise RuntimeError("GitHub Copilot is still signed in with the same account")
            return await asyncio.to_thread(_staying, left, ended.has_more_users is True)
        finally:
            await _safe_stop(client)
    return None


def _identity(auth: Any) -> tuple[Any, ...]:
    return tuple(getattr(auth, name, None) for name in ("type", "host", "login"))


def _staying(auth: Any, more: bool = False) -> str | None:
    """Name each sign-in that a sign-out leaves; *auth* is the one the runtime uses then."""
    from omnigent.onboarding.copilot_auth import (
        COPILOT_TOKEN_ENV_VARS,
        copilot_github_token_configured,
    )

    env = _session_env()
    # In the order in which sessions take them.
    names: list[str] = []
    # A credential store that cannot be read raises an error of its own.
    with contextlib.suppress(Exception):
        if copilot_github_token_configured():
            names.append("the GitHub token of `omni setup`")
    names += [f"the variable {name}" for name in COPILOT_TOKEN_ENV_VARS if env.get(name)]
    first = f" Sessions use {names[0]} before an account that signs in." if names else ""
    kind = getattr(auth, "type", None)
    if kind == "user":
        names.append(f"the account {getattr(auth, 'login', None) or 'that signed in before'}")
    elif more:
        names.append("another account of GitHub Copilot")
    if kind == "gh-cli":
        names.append("the GitHub CLI")
    return f"Still signed in: {', '.join(names)}.{first}" if names else None


def _refused_by_github(token: str) -> str | None:
    """Ask GitHub whose *token* it is; return why it must not replace a stored one."""
    import httpx

    from omnigent.util.tls import client_ssl_context

    host = _host_url().partition("://")[2]
    if host == "github.com" or host.endswith(".ghe.com"):
        api = f"https://api.{host}"
    else:
        api = f"https://{host}/api/v3"
    try:
        status = httpx.get(
            f"{api}/user",
            headers={"Authorization": f"Bearer {token}"},
            timeout=_TOKEN_CHECK_TIMEOUT_S,
            verify=client_ssl_context(),
        ).status_code
    except Exception as exc:
        # Its text could hold the token.
        return f"could not ask GitHub about the token ({type(exc).__name__}), so nothing changed"
    if status == 200:
        return None
    if status in (401, 403):
        return f"GitHub refused the token (HTTP {status}), so nothing changed"
    return f"GitHub did not check the token (HTTP {status}), so nothing changed"


def store_copilot_token(token: str) -> str | None:
    """Store a GitHub token for Copilot as ``omni setup`` does; return why it was not stored.

    A token that was stored before stays unless GitHub takes the new one and it is stored whole.
    """
    from omnigent.errors import OmnigentError
    from omnigent.inner import copilot_executor, copilot_models
    from omnigent.onboarding import secrets as secret_store
    from omnigent.onboarding.copilot_auth import (
        COPILOT_SECRET_NAME,
        copilot_github_token_settings,
        looks_like_github_copilot_token,
    )
    from omnigent.onboarding.fork_copilot_install import copilot_sdk_is_installed
    from omnigent.onboarding.harness_auth import _config_writer

    token = token.strip()
    if not looks_like_github_copilot_token(token):
        # ``omni setup`` asks whether to store it anyway.
        return (
            "GitHub Copilot takes a fine-grained token (github_pat_) or an OAuth token (gho_), "
            "not a classic one (ghp_)"
        )
    if refused := _refused_by_github(token):
        return refused
    # The text of an error could hold a token, so only its type is told.
    try:
        earlier = secret_store.load_secret(COPILOT_SECRET_NAME)
    except OmnigentError:
        earlier = None  # no keyring here, and none in the file that is used instead
    except Exception as exc:
        return f"could not store the token ({type(exc).__name__})"
    if earlier and copilot_sdk_is_installed():  # GitHub also knows accounts without Copilot
        models = None
        asked = copilot_models._list_with_client(token, copilot_executor._configured_github_host())
        with contextlib.suppress(Exception):
            models = asyncio.run(asyncio.wait_for(asked, _CALL_TIMEOUT_S))
        if not models:
            return "GitHub Copilot lists no models for the token, so nothing changed"
    try:
        secret_store.store_secret(COPILOT_SECRET_NAME, token)
        if secret_store.load_secret(COPILOT_SECRET_NAME) != token:
            raise PermissionError  # the keyring, which is read before the file, refused it
        _load, save = _config_writer()
        settings = copilot_github_token_settings(f"keychain:{COPILOT_SECRET_NAME}")
        save(settings, deep_merge_providers=True)
    except Exception as exc:
        reason = f"could not store the token ({type(exc).__name__})"
        try:
            if earlier is None:
                secret_store.delete_secret(COPILOT_SECRET_NAME)
            elif secret_store.load_secret(COPILOT_SECRET_NAME) != earlier:
                secret_store.store_secret(COPILOT_SECRET_NAME, earlier)
            elif (kept := secret_store._read_secrets_file()).get(COPILOT_SECRET_NAME) == token:
                del kept[COPILOT_SECRET_NAME]
                secret_store._write_secrets_file(kept)
        except Exception as again:
            return f"{reason}, nor put the earlier one back ({type(again).__name__})"
        return reason
    return None
