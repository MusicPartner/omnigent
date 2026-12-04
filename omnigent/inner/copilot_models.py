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
import sys
from collections.abc import Awaitable, Callable
from typing import Any

from omnigent._platform import IS_WINDOWS

_logger = logging.getLogger(__name__)

COPILOT_HARNESS = "copilot"
LIST_MODELS_TIMEOUT_S = 20.0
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


def _sdk_version() -> str:
    try:
        return importlib.metadata.version("github-copilot-sdk")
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
        rows.append(row)
    return rows


async def _list_with_client(token: str | None, host: str | None) -> list[dict[str, object]]:
    from copilot import CopilotClient

    from omnigent.inner.copilot_executor import COPILOT_HOST_ENV_VAR, _safe_stop

    env = dict(os.environ)
    if host:
        env[COPILOT_HOST_ENV_VAR] = host
    else:
        env.pop(COPILOT_HOST_ENV_VAR, None)
    client = CopilotClient(github_token=token, log_level="error", env=env)
    try:
        await client.start()
        return _rows(await client.list_models())
    finally:
        await _safe_stop(client)


async def copilot_model_rows() -> list[dict[str, object]] | None:
    """Return the account's Copilot model rows, or ``None`` on any failure."""
    from omnigent.models import model_catalog_store

    # Without the optional SDK the harness itself is unavailable; answer as before, quietly.
    if "copilot" not in sys.modules and importlib.util.find_spec("copilot") is None:
        return None
    try:
        kind, token, host = _credential()
        fingerprint = model_catalog_store.fingerprint_of(
            COPILOT_HARNESS, kind, host, _sdk_version()
        )

        async def resolve() -> list[dict[str, Any]] | None:
            rows = await asyncio.wait_for(
                _list_with_client(token, host), timeout=LIST_MODELS_TIMEOUT_S
            )
            return list(rows) if rows else None

        rows = await model_catalog_store.ensure_catalog(COPILOT_HARNESS, fingerprint, resolve)
    except Exception:  # no list, never a crash
        _logger.warning("Copilot model list unavailable", exc_info=True)
        return None
    return list(rows) if rows else None


def wrap_handle_model_options(original: Callable[..., Awaitable[Any]]) -> Callable[..., Any]:
    """Answer ``copilot`` model options from the account list on Windows hosts."""

    @functools.wraps(original)
    async def wrapper(self: Any, frame: Any) -> Any:
        if IS_WINDOWS:
            from omnigent.harness_aliases import canonicalize_harness
            from omnigent.host.connect import HostModelOptionsResultFrame

            harness = canonicalize_harness(frame.harness) or frame.harness
            if harness == COPILOT_HARNESS:
                rows = await copilot_model_rows()
                if rows:
                    return HostModelOptionsResultFrame(
                        request_id=frame.request_id,
                        status="ok",
                        models=rows,
                        routable_models=[str(row["id"]) for row in rows],
                    )
        return await original(self, frame)

    return wrapper
