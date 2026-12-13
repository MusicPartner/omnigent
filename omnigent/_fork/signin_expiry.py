"""A host's harness sign-in flow expires when the server's does (one shared constant)."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _login_completion_timeout(original: Any, module: Any) -> float:
    from omnigent.host.frames import HARNESS_LOGIN_TIMEOUT_S

    return HARNESS_LOGIN_TIMEOUT_S


register(
    Patch(
        "omnigent.host.connect",
        "HARNESS_LOGIN_COMPLETION_TIMEOUT_S",
        _login_completion_timeout,
        None,
        "end a host's sign-in flow after the server's five minutes, not fifteen",
    )
)
