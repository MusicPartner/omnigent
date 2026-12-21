"""Windows guard for the Copilot gateway and model provider (``_fork/windows_copilot_gateway``)."""

from __future__ import annotations

import functools
import os
from collections.abc import Callable
from typing import Any

from omnigent._platform import IS_WINDOWS
from omnigent.errors import ErrorCode, OmnigentError

GATEWAY_UNSUPPORTED = (
    "Copilot through the Databricks AI Gateway is not supported on Windows; "
    "sign in to GitHub Copilot or use a project connection"
)
PROVIDER_UNSUPPORTED = (
    "Copilot through a model provider is not supported on Windows; "
    "sign in to GitHub Copilot or use a project connection"
)
_ENV_GATEWAY = "HARNESS_COPILOT_GATEWAY"
_ENV_PROVIDER_BASE_URL = "HARNESS_COPILOT_PROVIDER_BASE_URL"


def wrap_resolve_gateway_config(original: Callable[[], Any]) -> Callable[[], Any]:
    """Fail a Windows session that requests the gateway rather than run it on GitHub silently."""

    @functools.wraps(original)
    def resolve() -> Any:
        if IS_WINDOWS and os.environ.get(_ENV_GATEWAY, "").strip().lower() in ("1", "true", "yes"):
            raise RuntimeError(GATEWAY_UNSUPPORTED)
        return original()

    return resolve


def wrap_resolve_provider_config(original: Callable[[], Any]) -> Callable[[], Any]:
    """Fail a Windows session that requests a model provider, which cannot mint its token."""

    @functools.wraps(original)
    def resolve() -> Any:
        if IS_WINDOWS and os.environ.get(_ENV_PROVIDER_BASE_URL, "").strip():
            raise RuntimeError(PROVIDER_UNSUPPORTED)
        return original()

    return resolve


def wrap_selected_provider(original: Callable[..., Any]) -> Callable[..., Any]:
    """Report a selected model provider as unusable on Windows, so setup refuses it."""

    @functools.wraps(original)
    def selected(*args: Any, **kwargs: Any) -> Any:
        entry = original(*args, **kwargs)
        if IS_WINDOWS and entry is not None:
            raise OmnigentError(PROVIDER_UNSUPPORTED, code=ErrorCode.INVALID_INPUT)
        return entry

    return selected


def wrap_default_provider(original: Callable[..., Any]) -> Callable[..., Any]:
    """Report no Databricks default provider on Windows, so implicit selection stays on GitHub."""

    @functools.wraps(original)
    def provider(*args: Any, **kwargs: Any) -> Any:
        return None if IS_WINDOWS else original(*args, **kwargs)

    return provider
