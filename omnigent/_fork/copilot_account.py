"""Settings signs GitHub Copilot in and out, and stores its token, as for Claude Code and Codex.

The routes, the checks of who may use them, the frames and the time limits are the ones that
those harnesses have; Copilot only joins their lists.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from omnigent._fork.patches import Patch, register
from omnigent.acp_builtin_agents import builtin_acp_harness

FAMILY = "copilot"
# They share one sign-in, so each of them stands for all.
_HARNESSES = frozenset({FAMILY, "copilot-native", "native-copilot", "acp:copilot-cli"})
_HOST = "omnigent.host.connect"
_ROUTES = "omnigent.server.routes.hosts"
_SHARED = "Copilot's forms share a sign-in"
# A host that signs Copilot in and out, and stores its token.
CAP_COPILOT_LOGIN = "copilot_login"


def _advertise_login(capabilities: list[str], module: object) -> list[str]:
    if CAP_COPILOT_LOGIN not in capabilities:
        capabilities.append(CAP_COPILOT_LOGIN)
    return capabilities


def _needs_new_host(original: Callable[..., Any], module: Any) -> Any:
    """Say that an older host must be updated: its own answer names Codex only."""

    @functools.wraps(original)
    async def request(*, host_conn: Any, **kwargs: Any) -> Any:
        harness = kwargs["frame"].harness if "frame" in kwargs else kwargs["harness"]
        if harness in _HARNESSES and CAP_COPILOT_LOGIN not in host_conn.hello.capabilities:
            raise module.HTTPException(
                status_code=501,
                detail="Update Omnigent on this machine to change GitHub Copilot's sign-in here.",
            )
        return await original(host_conn=host_conn, **kwargs)

    return request


def _account_key(original: Callable[[str | None], str | None], module: Any) -> Any:
    @functools.wraps(original)
    def account_key(harness: str | None) -> str | None:
        # A person's own entry for the same program, ``acp:copilot-cli--<name>``, signs in as it.
        known = (builtin_acp_harness(harness) or harness) in _HARNESSES
        return FAMILY if known else original(harness)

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


def _credential_harnesses(original: Callable[[], frozenset[str]], module: Any) -> Any:
    @functools.wraps(original)
    def configurable() -> frozenset[str]:
        return original() | _HARNESSES

    return configurable


def _store_token(original: Callable[..., Any], module: Any) -> Any:
    """Keep Copilot's token in its own setting: it is no model provider's key."""

    @functools.wraps(original)
    def handle(self: Any, frame: Any) -> Any:
        if frame.harness not in _HARNESSES:
            return original(self, frame)
        from omnigent.onboarding.copilot_account_change import store_copilot_token

        refused = (
            store_copilot_token(frame.secret_value or "")
            if frame.kind == "key"
            else "GitHub Copilot takes a GitHub token only"
        )
        if refused is not None:
            return module.HostStoreSecretResultFrame(
                request_id=frame.request_id, status="failed", error=refused
            )
        configured, accounts = self._fresh_harness_state()
        return module.HostStoreSecretResultFrame(
            request_id=frame.request_id,
            status="ok",
            configured_harnesses=configured,
            harness_accounts=accounts,
            gateway_inference=module.gateway_inference_map(),
        )

    return handle


for _patch in (
    Patch(
        "omnigent.host.frames",
        "HOST_CAPABILITIES",
        _advertise_login,
        None,
        "advertise that this host changes Copilot's sign-in",
        layer=4,
    ),
    *(
        Patch(_ROUTES, name, _needs_new_host, mark, "say that an older host must be updated")
        for name, mark in (
            ("_proxy_harness_login_start", "3bb5f4dd2675efdf"),
            ("_proxy_harness_logout", "bf6644b90e5ba253"),
            ("_proxy_store_secret", "b9f1768dd4d62e77"),
        )
    ),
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
    Patch(_HOST, "_logout_of", _logout_of, "6fa25bd3a12dc287", "sign Copilot out"),
    Patch(
        _HOST,
        "HostProcess._handle_store_secret",
        _store_token,
        "291c63dfc713127d",
        "store Copilot's GitHub token from Settings",
    ),
    Patch(
        "omnigent.onboarding.harness_install",
        "ui_credential_configurable_harnesses",
        _credential_harnesses,
        "a63c4335e43a24dc",
        "Settings may store Copilot's GitHub token",
    ),
):
    register(_patch)
