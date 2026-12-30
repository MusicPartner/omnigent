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


_NO_SECRETS = _NoSecrets()


@contextlib.asynccontextmanager
async def _within(seconds: float, advice: str = "") -> AsyncIterator[None]:
    """Limit the time, and turn each failure into a text that a person may see."""
    try:
        async with asyncio.timeout(seconds):
            yield
    except TimeoutError:
        reason = "GitHub Copilot did not answer in time"
    except Exception as exc:
        reason = _reason(exc)
    else:
        return
    # Without the first error, whose text could hold a secret.
    raise RuntimeError(f"{reason}. {advice}".strip()) from None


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

    for name in ("copilot._jsonrpc", "copilot.client"):
        logging.getLogger(name).addFilter(_NO_SECRETS)
    env = {key: value for key, value in os.environ.items() if key not in COPILOT_TOKEN_ENV_VARS}
    env.pop(COPILOT_HOST_ENV_VAR, None)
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

    The SDK has no public call for it yet, so this sends the runtime's own ones by name. A runtime
    that lacks them refuses the first, and the person is told the command to run.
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
            step = begun.get("step") or {}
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
            return False, _reason(exc)
        status = (step.get("result") or {}).get("status")
        if status == "needs-plaintext-consent":
            # A person decides that, so the flow ends without an answer and nothing is kept.
            with contextlib.suppress(Exception):
                await self.cancel(login_id)
            return False, f"This machine has no safe place for the sign-in. {_BY_HAND}"
        if step.get("kind") == "completed" and status in (None, "completed"):
            return True, None
        message = step.get("message")
        return False, _reason(message) if message else "GitHub did not sign the account in"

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
        answer = await rpc.request(f"account.deviceCodeLogin.{name}", params, **options)
        return answer if isinstance(answer, dict) else {}


async def copilot_logout() -> None:
    """End the account that Copilot's own sign-in uses now, if it has one.

    A stored token and a token variable stay, and so does the sign-in of another program.
    """
    from omnigent.inner.copilot_executor import _safe_stop

    async with _within(_LOGOUT_TIMEOUT_S):
        client = await _start_client()
        try:
            from copilot.rpc import AccountLogoutRequest

            account = client.rpc.account
            used = (await account.get_current_auth(timeout=_CALL_TIMEOUT_S)).auth_info
            if used is not None and used.type == "user":
                request = AccountLogoutRequest(auth_info=used)
                await account.logout(request, timeout=_CALL_TIMEOUT_S)
        finally:
            await _safe_stop(client)


def store_copilot_token(token: str) -> str | None:
    """Store a GitHub token for Copilot as ``omni setup`` does; return why it was not stored."""
    from omnigent.onboarding import secrets as secret_store
    from omnigent.onboarding.copilot_auth import (
        COPILOT_SECRET_NAME,
        copilot_github_token_settings,
        looks_like_github_copilot_token,
    )
    from omnigent.onboarding.harness_auth import _config_writer

    token = token.strip()
    if not looks_like_github_copilot_token(token):
        # ``omni setup`` asks whether to store it anyway.
        return (
            "GitHub Copilot takes a fine-grained token (github_pat_) or an OAuth token (gho_), "
            "not a classic one (ghp_)"
        )
    try:
        secret_store.store_secret(COPILOT_SECRET_NAME, token)
        _load, save = _config_writer()
        settings = copilot_github_token_settings(f"keychain:{COPILOT_SECRET_NAME}")
        save(settings, deep_merge_providers=True)
    except Exception as exc:
        # Its text could hold the token.
        return f"could not store the token ({type(exc).__name__})"
    return None
