"""Block out-of-scope traffic and minimize harness telemetry (all platforms).

On while the server enforces the ``outbound_privacy`` setting, read on each call so it turns
on and off live. Off, every wrapper calls the upstream function unchanged. The Omnigent
server, configured LLM gateways, user MCP servers and git hosts are not affected.

Wrappers that need a registry key of their own are registered below. What the harness
launches receive (Claude Code and Copilot CLI telemetry switches, the Codex analytics
override) is one launch contributor; the stage wrappers that apply it are in
``launch_stages``.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
import os
import sys
from collections.abc import Callable, Mapping
from typing import Any

from omnigent._fork.central_settings import registry
from omnigent._fork.patches import Patch, register
from omnigent._fork.server_app import ForkServer, ServerPart, register_server_part
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)

CLAUDE_CODE_PRIVACY_ENV: dict[str, str] = {
    "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1",
}
# Turning telemetry off also stops Claude Code's feature-flag fetch, which is what enables its
# PowerShell tool by default on Windows; this built-in switch restores that default.
CLAUDE_CODE_POWERSHELL_TOOL_ENV = "CLAUDE_CODE_USE_POWERSHELL_TOOL"
CODEX_DISABLE_ANALYTICS = "analytics.enabled=false"
# Launches that take Claude Code's switches as environment, and Codex's as ``-c`` overrides.
_CLAUDE_ENV_LAUNCHES = {
    (LaunchStage.WORKER_SPAWN, "claude-sdk"),
    (LaunchStage.NATIVE_LAUNCH, "claude-native"),
}
_CODEX_LAUNCHES = {
    (LaunchStage.AGENT_PROCESS, "codex"),
    (LaunchStage.NATIVE_LAUNCH, "codex-native"),
}
_COPILOT_LAUNCHES = {
    (LaunchStage.AGENT_PROCESS, "copilot"),
    (LaunchStage.NATIVE_SESSION, "copilot-native"),
}


def outbound_privacy_enabled() -> bool:
    """Whether the server enforces outbound privacy, or did when this host last heard from it."""
    from omnigent._fork.central_settings import state

    return state.central_value("outbound_privacy") is True


def _is_windows() -> bool:
    return sys.platform == "win32"


def claude_privacy_env(env: Mapping[str, str]) -> dict[str, str]:
    """Claude Code's privacy switches for *env*, keeping its Windows PowerShell default.

    A ``CLAUDE_CODE_USE_POWERSHELL_TOOL`` the user set (in *env* or this process) is kept.
    """
    privacy = dict(CLAUDE_CODE_PRIVACY_ENV)
    if _is_windows() and CLAUDE_CODE_POWERSHELL_TOOL_ENV not in env:
        privacy[CLAUDE_CODE_POWERSHELL_TOOL_ENV] = os.environ.get(
            CLAUDE_CODE_POWERSHELL_TOOL_ENV, "1"
        )
    return privacy


def wrap_is_disabled(original: Callable[[], bool]) -> Callable[[], bool]:
    """Report telemetry as opted out, so ``emit`` drops events and the host hello says so.

    Like upstream's, it never raises: a setting that cannot be read counts as opted out.
    """

    @functools.wraps(original)
    def is_disabled() -> bool:
        if original():
            return True
        try:
            return outbound_privacy_enabled()
        except Exception:  # noqa: BLE001 - upstream's contract
            return True

    return is_disabled


def wrap_update_check(original: Callable[..., None]) -> Callable[..., None]:
    """Skip the CLI update notice and the background cache refresh."""

    @functools.wraps(original)
    def update_check(*args: Any, **kwargs: Any) -> None:
        if not outbound_privacy_enabled():
            original(*args, **kwargs)

    return update_check


def launch_contribution(request: LaunchRequest) -> LaunchContribution | None:
    """What a harness launch gets while outbound privacy is on.

    Claude Code's privacy switches for the claude-sdk spawn and the native terminal, the
    Codex analytics override for the SDK worker and the native app-server, and the Copilot
    CLI telemetry switch for the Copilot SDK runtime, the native terminal and a Copilot CLI
    ACP agent.
    """
    from omnigent.inner.copilot_cli_agent import COPILOT_PRIVACY_ENV, drives_copilot_cli

    if not outbound_privacy_enabled():
        return None
    launch = (request.stage, request.harness)
    if launch in _CLAUDE_ENV_LAUNCHES:
        return LaunchContribution(env=claude_privacy_env(request.env or {}))
    if launch in _CODEX_LAUNCHES:
        return LaunchContribution(config_overrides=(CODEX_DISABLE_ANALYTICS,))
    if launch in _COPILOT_LAUNCHES or (
        launch == (LaunchStage.AGENT_PROCESS, "acp") and drives_copilot_cli(request.executor)
    ):
        return LaunchContribution(env=COPILOT_PRIVACY_ENV)
    return None


def wrap_resolve_databricks_token(original: Callable[..., Any]) -> Callable[..., Any]:
    """Return no SDK credential, without calling the SDK or logging its failure."""

    @functools.wraps(original)
    def _resolve(self: Any, *args: Any, **kwargs: Any) -> Any:
        if outbound_privacy_enabled():
            return None
        return original(self, *args, **kwargs)

    return _resolve


def wrap_read_databrickscfg(original: Callable[..., Any]) -> Callable[..., Any]:
    """Skip ambient Databricks SDK discovery in the ``omni`` client's remote-server auth.

    With no profile named, the SDK walks ``~/.databrickscfg`` and mints a workspace OAuth
    token: a workspace the user did not configure for Omnigent. A profile named by the
    caller, or by ``DATABRICKS_CONFIG_PROFILE``, is configuration and still resolves.
    """

    @functools.wraps(original)
    def read(profile: str | None = None) -> Any:
        named = profile or os.environ.get("DATABRICKS_CONFIG_PROFILE")
        if not named and outbound_privacy_enabled():
            return None
        return original(profile)

    return read


def _is_disabled(original: Any, module: Any) -> Any:
    return wrap_is_disabled(original)


def _update_check(original: Any, module: Any) -> Any:
    return wrap_update_check(original)


def _resolve_databricks_token(original: Any, module: Any) -> Any:
    return wrap_resolve_databricks_token(original)


def _read_databrickscfg(original: Any, module: Any) -> Any:
    return wrap_read_databrickscfg(original)


register_launch_contributor(
    LaunchContributor(
        "privacy",
        300,
        frozenset(
            {
                LaunchStage.WORKER_SPAWN,
                LaunchStage.AGENT_PROCESS,
                LaunchStage.NATIVE_LAUNCH,
                LaunchStage.NATIVE_SESSION,
            }
        ),
        launch_contribution,
    )
)

register(
    Patch(
        "omnigent.telemetry.client",
        "is_disabled",
        _is_disabled,
        "2b5cb4b9a6c79bd2",
        "report telemetry opted out, so emit drops events and the host hello says so",
    )
)
register(
    Patch(
        "omnigent.telemetry",
        "is_disabled",
        _is_disabled,
        "2b5cb4b9a6c79bd2",
        "re-export the opt-out check so package callers see the same answer",
    )
)
register(
    Patch(
        "omnigent.update_check",
        "maybe_show_update_notice",
        _update_check,
        "fb1ad4f516ec12ef",
        "skip the CLI update notice",
    )
)
register(
    Patch(
        "omnigent.update_check",
        "refresh_update_cache",
        _update_check,
        "65415ab706dabe6d",
        "skip the background update-cache refresh",
    )
)
register(
    Patch(
        "omnigent.inner.databricks_executor",
        "_ReusedDatabricksTokenSource._resolve",
        _resolve_databricks_token,
        "be9d538d21fbb3c3",
        "return no Databricks SDK credential while outbound privacy is on",
    )
)
register(
    Patch(
        "omnigent.chat",
        "_read_databrickscfg",
        _read_databrickscfg,
        "72dedf33c0c5997e",
        "skip ambient Databricks SDK discovery in the client's remote-server auth",
    )
)
registry.register(
    registry.CentralSetting(
        name="outbound_privacy",
        title="Outbound privacy",
        description=(
            "Turns off usage reporting by Omnigent, Claude Code, Codex and GitHub Copilot, and "
            "Omnigent's own update checks."
        ),
        default_value=True,
        allowed_values=(True,),
        applies=registry.APPLIES_NOW,
        host_delivered=True,
        env_var="OMNIGENT_SERVER_OUTBOUND_PRIVACY",
        order=10,
    )
)


def _add_frontend_features(server: ForkServer, features: dict[str, bool]) -> None:
    # Stops the web's GitHub image requests, also while the setting is not known yet.
    central = server.central_settings
    features["outbound_privacy"] = (
        not central.known("outbound_privacy")
        or central.enforced_value("outbound_privacy", cached=True) is True
    )


register_server_part(
    ServerPart("outbound privacy", 36, add_frontend_features=_add_frontend_features)
)
