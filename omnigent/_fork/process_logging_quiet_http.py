"""Keep per-request httpx INFO lines out of the process log (all platforms)."""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from typing import Any

from omnigent._fork.patches import Patch, register

_HTTP_CLIENT_LOGGERS = ("httpx", "httpcore")


def _quiet_http_clients(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    @functools.wraps(original)
    def configure_process_logging(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        for name in _HTTP_CLIENT_LOGGERS:
            logging.getLogger(name).setLevel(logging.WARNING)
        return result

    return configure_process_logging


register(
    Patch(
        "omnigent.process_logging",
        "configure_process_logging",
        _quiet_http_clients,
        "bebe01d7475838f4",
        "keep per-request httpx INFO lines out of the process log",
    )
)
