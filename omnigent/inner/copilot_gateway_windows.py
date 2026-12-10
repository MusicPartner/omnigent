"""Windows guard for the Databricks Copilot gateway (see ``_fork/windows_copilot_gateway``)."""

from __future__ import annotations

import functools
import os
from collections.abc import Callable
from typing import Any

from omnigent._platform import IS_WINDOWS

GATEWAY_UNSUPPORTED = (
    "Copilot through the Databricks AI Gateway is not supported on Windows; "
    "sign in to GitHub Copilot or use a project connection"
)
_ENV_GATEWAY = "HARNESS_COPILOT_GATEWAY"


def wrap_resolve_gateway_config(original: Callable[[], Any]) -> Callable[[], Any]:
    """Fail a Windows session that requests the gateway rather than run it on GitHub silently."""

    @functools.wraps(original)
    def resolve() -> Any:
        if IS_WINDOWS and os.environ.get(_ENV_GATEWAY, "").strip().lower() in ("1", "true", "yes"):
            raise RuntimeError(GATEWAY_UNSUPPORTED)
        return original()

    return resolve


def wrap_default_provider(original: Callable[..., Any]) -> Callable[..., Any]:
    """Report no Databricks default provider on Windows, so implicit selection stays on GitHub."""

    @functools.wraps(original)
    def provider(*args: Any, **kwargs: Any) -> Any:
        return None if IS_WINDOWS else original(*args, **kwargs)

    return provider
