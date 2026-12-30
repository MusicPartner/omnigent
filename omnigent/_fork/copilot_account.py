"""Settings signs GitHub Copilot in and out, as Claude Code and Codex.

The routes, the checks of who may use them, the frames and the time limits are the ones that
those harnesses have; Copilot only joins their lists.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from omnigent._fork.patches import Patch, register

FAMILY = "copilot"
# They share one sign-in, so each of them stands for all.
_HARNESSES = frozenset({FAMILY, "copilot-native", "native-copilot", "acp:copilot-cli"})
_HOST = "omnigent.host.connect"
_ROUTES = "omnigent.server.routes.hosts"
_SHARED = "Copilot's forms share a sign-in"


def _account_key(original: Callable[[str | None], str | None], module: Any) -> Any:
    @functools.wraps(original)
    def account_key(harness: str | None) -> str | None:
        return FAMILY if harness in _HARNESSES else original(harness)

    return account_key


def _with_copilot(original: frozenset[str], module: Any) -> frozenset[str]:
    return original | {FAMILY}


def _login_session_type(original: Callable[[str | None], Any], module: Any) -> Any:
    @functools.wraps(original)
    def session_type(harness: str | None) -> Any:
        if harness != FAMILY:
            return original(harness)
        from omnigent.onboarding.copilot_account_change import CopilotLoginSession

        return CopilotLoginSession

    return session_type


def _logout_of(original: Callable[[str | None], Any], module: Any) -> Any:
    @functools.wraps(original)
    def logout_of(harness: str | None) -> Any:
        if harness != FAMILY:
            return original(harness)
        from omnigent.onboarding.copilot_account_change import copilot_logout

        return copilot_logout

    return logout_of


for _patch in (
    *(
        Patch(module, "harness_account_key", _account_key, "42a9cc8d25a37c7a", _SHARED)
        for module in (_HOST, _ROUTES)
    ),
    *(
        Patch(_ROUTES, name, _with_copilot, None, "Settings signs Copilot in and out")
        for name in ("_DEVICE_LOGIN_HARNESSES", "_LOGOUT_HARNESSES")
    ),
    Patch(
        _HOST,
        "_login_session_type",
        _login_session_type,
        "7e38531f6d59e56d",
        "sign Copilot in with a one-time code",
    ),
    Patch(_HOST, "_logout_of", _logout_of, "dc93523af6cae417", "sign Copilot out"),
):
    register(_patch)
