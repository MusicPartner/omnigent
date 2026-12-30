"""Copilot account model list for the launch picker (fork feature).

Upstream candidate: the host answers "model options" for ``copilot`` by
starting a short-lived SDK client with the executor's credential resolution and
listing the account's models. Rows are cached in the model catalog store keyed by
the credential source kind (never the token value) and the SDK version.
"""

from __future__ import annotations

import asyncio
import functools
import importlib.metadata
import importlib.util
import logging
import os
import re
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Any

_logger = logging.getLogger(__name__)

COPILOT_HARNESS = "copilot"
COPILOT_NATIVE_HARNESS = "copilot-native"
LIST_MODELS_TIMEOUT_S = 20.0
# The server gives up after 15 s, so the host answers before that while the look-up goes on.
ANSWER_WITHIN_S = 13.0
_STILL_LOADING = "The model list is still loading. Open the list again."
_NO_LIST = (
    "No model list: it could not be read on this host. Check that GitHub Copilot is installed "
    "and signed in there."
)
# Keeps a look-up alive that outlasts its answer, so that it fills the catalog.
_listings: set[asyncio.Task[tuple[list[dict[str, object]] | None, str | None]]] = set()
# A failed listing is answered from memory for this long; a new credential kind probes at once.
FAILURE_RETRY_AFTER_S = 60.0
_recent_failures: dict[str, tuple[float, str | None]] = {}
# Copilot's own default: the service picks the model per request.
_COPILOT_DEFAULT_MODEL = "auto"


def _credential() -> tuple[str, str | None, str | None]:
    """Return ``(source kind, token, host)`` using the executor's resolution."""
    from omnigent.inner.copilot_executor import _ambient_github_token, _configured_github_host
    from omnigent.onboarding.copilot_auth import resolve_copilot_github_token

    host = _configured_github_host()
    stored = resolve_copilot_github_token()
    if stored:
        return "config-token", stored, host
    ambient = _ambient_github_token(host)
    if ambient:
        return "ambient-token", ambient, host
    return "cli-login", None, host


def _account_key(kind: str, token: str | None) -> str:
    """Identify the account behind the credential without storing the token itself."""
    from omnigent.onboarding.copilot_refused_token import token_mark

    if mark := token_mark(token):
        return mark
    if kind == "cli-login":
        from omnigent.onboarding.copilot_cli_login import copilot_cli_login_user

        return copilot_cli_login_user() or ""
    return ""


def _sdk_installed() -> bool:
    return "copilot" in sys.modules or importlib.util.find_spec("copilot") is not None


def _sdk_version() -> str:
    try:
        return importlib.metadata.version("microsoft-copilot-sdk")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _rows(models: list[Any]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for model in models:
        model_id = getattr(model, "id", None)
        if not isinstance(model_id, str) or not model_id:
            continue
        name = getattr(model, "name", None)
        row: dict[str, object] = {
            "id": model_id,
            "model": model_id,
            "displayName": name or model_id,
        }
        # Copilot's "auto" lets the service pick the model, which is what a session without a
        # pinned model gets; the picker labels the default from this flag.
        if model_id == _COPILOT_DEFAULT_MODEL:
            row["isDefault"] = True
        # Per-model effort levels, in the shared native-catalog shape the picker reads.
        efforts = getattr(model, "supported_reasoning_efforts", None) or []
        supported = [effort for effort in efforts if isinstance(effort, str) and effort]
        if supported:
            row["supportedReasoningEfforts"] = [{"reasoningEffort": e} for e in supported]
        default_effort = getattr(model, "default_reasoning_effort", None)
        if isinstance(default_effort, str) and default_effort in supported:
            row["defaultReasoningEffort"] = default_effort
        rows.append(row)
    return rows


async def _list_with_client(token: str | None, host: str | None) -> list[dict[str, object]]:
    import asyncio

    from copilot import CopilotClient, RuntimeConnection

    from omnigent.inner.copilot_executor import COPILOT_HOST_ENV_VAR, _safe_stop

    env = dict(os.environ)
    if host:
        env[COPILOT_HOST_ENV_VAR] = host
    else:
        env.pop(COPILOT_HOST_ENV_VAR, None)
    # Constructing the client may download the runtime, so keep it off the loop.
    client = await asyncio.to_thread(
        CopilotClient,
        mode="coding-agent",
        runtime=RuntimeConnection.for_spawned_stdio(env=env),
        github={"token": token},
        observability={"log_level": "error"},
    )
    try:
        await client.start()
        return _rows(await client.list_models())
    finally:
        await _safe_stop(client)


_CREDENTIAL_LABELS = {
    "config-token": "the GitHub token from `omnigent setup`",
    "ambient-token": "the GitHub token from the environment or the gh CLI",
    "cli-login": "the `copilot login` session",
}
NOT_ALLOWED_HINT = (
    "GitHub knows this sign-in but does not let it use Copilot. Check the account's Copilot plan, "
    "your organization's Copilot policies and, for a token, its permission for Copilot requests."
)
_HTTP_STATUS = re.compile(r'"status"\s*:\s*(40[13])')
_HTTP_BODY = re.compile(r'"body"\s*:\s*"([^"\\]*)')


def _rejection(kind: str, exc: BaseException) -> str | None:
    """Return a user-facing reason when Copilot refused the credential (HTTP 401/403)."""
    from omnigent.onboarding.copilot_cli_login import COPILOT_LOGIN_HINT, redact_token_text
    from omnigent.onboarding.copilot_refused_token import STORED_TOKEN_HINT

    text = str(exc)
    status = _HTTP_STATUS.search(text)
    if status is None:
        return None
    body = _HTTP_BODY.search(text)
    # The reason reaches the web UI: keep it short and never echo a token-like value.
    message = redact_token_text(body.group(1).strip()) if body else ""
    detail = f"HTTP {status.group(1)}" + (f": {message}" if message else "")

    label = _CREDENTIAL_LABELS.get(kind, "the GitHub credential")
    hint = STORED_TOKEN_HINT if kind == "config-token" else COPILOT_LOGIN_HINT
    if status.group(1) == "403":
        hint = NOT_ALLOWED_HINT
    return f"GitHub Copilot rejected {label} ({detail}). {hint}"


async def copilot_model_listing() -> tuple[list[dict[str, object]] | None, str | None]:
    """Return ``(rows, None)``, or ``(None, reason)`` when Copilot refused the credential.

    Other failures return ``(None, None)`` so the caller keeps the default answer.
    """
    from omnigent.models import model_catalog_store
    from omnigent.onboarding.copilot_refused_token import (
        forget_refusal,
        note_refusal,
        token_mark,
    )

    # Without the optional SDK the harness itself is unavailable; answer as before, quietly.
    if not _sdk_installed():
        return None, None
    kind, token = "unknown", None
    fingerprint: str | None = None
    try:
        # Credential resolution can run the gh CLI; keep it off the host's event loop.
        kind, token, host = await asyncio.to_thread(_credential)
        fingerprint = model_catalog_store.fingerprint_of(
            COPILOT_HARNESS, kind, host, _account_key(kind, token), _sdk_version()
        )
        failure = _recent_failures.get(fingerprint)
        if failure is not None and time.monotonic() - failure[0] < FAILURE_RETRY_AFTER_S:
            return None, failure[1]

        async def resolve() -> list[dict[str, Any]] | None:
            rows = await asyncio.wait_for(
                _list_with_client(token, host), timeout=LIST_MODELS_TIMEOUT_S
            )
            if rows and kind == "config-token":
                forget_refusal()
            return list(rows) if rows else None

        rows = await model_catalog_store.ensure_catalog(COPILOT_HARNESS, fingerprint, resolve)
    except Exception as exc:  # no list, never a crash
        reason = _rejection(kind, exc)
        if reason is not None:
            _logger.warning("Copilot model list unavailable: %s", reason)
            # A 403 is about what the account may do, not about the token.
            unauthorized = _HTTP_STATUS.findall(str(exc))[:1] == ["401"]
            if unauthorized and kind == "config-token" and (mark := token_mark(token)):
                note_refusal(mark)
        else:
            _logger.warning("Copilot model list unavailable", exc_info=True)
        if fingerprint is not None:
            # Each probe starts the Copilot CLI; don't repeat a failed one on every picker open.
            _recent_failures[fingerprint] = (time.monotonic(), reason)
        return None, reason
    if fingerprint is not None:
        _recent_failures.pop(fingerprint, None)
    return (list(rows) if rows else None), None


async def _cli_model_listing() -> tuple[list[dict[str, object]] | None, str | None]:
    """The models as the CLI lists them that the terminal starts, which needs no SDK.

    Returns ``(rows, None)``, or ``(None, reason)`` with a reason for the person.
    """
    import click

    from omnigent.harnesses.copilot_native.main import resolve_copilot_executable
    from omnigent.inner.acp_executor import AcpAgentConfig
    from omnigent.inner.acp_models import acp_model_rows
    from omnigent.inner.copilot_cli_agent import is_copilot_command
    from omnigent.native.shell import shell_join
    from omnigent.onboarding.copilot_auth import COPILOT_TOKEN_ENV_VARS
    from omnigent.onboarding.copilot_cli_login import (
        copilot_cli_login_user,
        copilot_program_sign_in,
    )
    from omnigent.onboarding.copilot_refused_token import STORED_TOKEN_HINT

    try:
        executable = resolve_copilot_executable()
    except click.ClickException:
        return None, "No model list: the GitHub Copilot program was not found on this host."
    command = shell_join([executable, "--acp"])
    if not is_copilot_command(command):
        # Under another name the probe would run without the privacy switch.
        _logger.warning("No model list: OMNIGENT_COPILOT_PATH names %s, not 'copilot'", executable)
        return None, (
            "No model list: OMNIGENT_COPILOT_PATH on this host names a program that is not "
            "called 'copilot', and Omnigent asks only that one for its models."
        )
    # The probe signs in like every Copilot ACP agent, which is as the terminal does.
    sign_in = await asyncio.to_thread(copilot_program_sign_in)
    tokens = [os.environ[name] for name in COPILOT_TOKEN_ENV_VARS if os.environ.get(name)]
    user = copilot_cli_login_user()
    if values := [*sign_in.values(), *tokens]:
        # Another token can be another account; only a hash of it goes into the cache key.
        user = f"{user}:{_account_key('ambient-token', chr(0).join(values))}"
    rows = await acp_model_rows(
        COPILOT_NATIVE_HARNESS,
        AcpAgentConfig(command=command, name="GitHub Copilot", omnigent_mcp=False),
        user=user,
    )
    if rows:
        return rows, None
    stored = COPILOT_TOKEN_ENV_VARS[0] in sign_in
    hint = STORED_TOKEN_HINT if stored else "Run `copilot login` on this host."
    return None, (
        "GitHub Copilot gave no model list. It may not be signed in, or it did not start "
        f"or answer in time; the host log has the details. {hint}"
    )


async def _listing(harness: str) -> tuple[list[dict[str, object]] | None, str | None]:
    rows, error = await copilot_model_listing()
    if harness == COPILOT_NATIVE_HARNESS and not _sdk_installed():
        rows, error = await _cli_model_listing()
    return rows, error


async def _listing_in_time(harness: str) -> tuple[list[dict[str, object]] | None, str | None]:
    """The listing, or a "still loading" reason when it takes longer than the server waits."""
    task = asyncio.create_task(_listing(harness))
    _listings.add(task)
    task.add_done_callback(_listings.discard)
    # ``wait`` leaves the task running; a repeated look-up joins its probe in the catalog store.
    done, _ = await asyncio.wait({task}, timeout=ANSWER_WITHIN_S)
    return task.result() if done else (None, _STILL_LOADING)


def wrap_handle_model_options(original: Callable[..., Awaitable[Any]]) -> Callable[..., Any]:
    """Answer ``copilot`` model options from the account list."""

    @functools.wraps(original)
    async def wrapper(self: Any, frame: Any) -> Any:
        from omnigent.harness_aliases import canonicalize_harness
        from omnigent.host.connect import HostModelOptionsResultFrame

        harness = canonicalize_harness(frame.harness) or frame.harness
        if harness not in (COPILOT_HARNESS, COPILOT_NATIVE_HARNESS):  # one account, one list
            return await original(self, frame)
        rows, error = await _listing_in_time(harness)
        if rows:
            return HostModelOptionsResultFrame(
                request_id=frame.request_id,
                status="ok",
                models=rows,
                routable_models=[str(row["id"]) for row in rows],
            )
        # Upstream would answer that model options are unsupported for Copilot.
        return HostModelOptionsResultFrame(
            request_id=frame.request_id, status="failed", error=error or _NO_LIST
        )

    return wrapper
