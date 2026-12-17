"""Stop outbound traffic that is not the product's job (all platforms).

Gated by the ``outbound_privacy`` release feature, read on each call so it turns on and
off live. Off, every wrapper calls the upstream function unchanged. The Omnigent server,
configured LLM gateways, user MCP servers and git hosts are not affected.

Wrappers that need a registry key of their own are registered below. Wrappers that must
share a key with another fork leaf are composed into that leaf's factory instead
(``windows_runner``, ``harness_connections``, ``acp_copilot_policy``).
"""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
import os
import sys
from collections.abc import Callable, Sequence
from typing import Any

from omnigent._fork.patches import Patch, register

# Claude Code's own telemetry, error reports and self-update checks.
CLAUDE_CODE_PRIVACY_ENV: dict[str, str] = {
    "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "DISABLE_AUTOUPDATER": "1",
}
# Turning telemetry off also stops Claude Code's feature-flag fetch, which is what enables its
# PowerShell tool by default on Windows; this built-in switch restores that default.
CLAUDE_CODE_POWERSHELL_TOOL_ENV = "CLAUDE_CODE_USE_POWERSHELL_TOOL"
# ``[analytics] enabled`` and ``check_for_update_on_startup`` in Codex 0.174.0 config.
CODEX_PRIVACY_CONFIG_OVERRIDES: tuple[str, ...] = (
    "analytics.enabled=false",
    "check_for_update_on_startup=false",
)
# The Copilot CLI skips its self-update when this is ``false`` (CLI 1.0.125).
COPILOT_PRIVACY_ENV: dict[str, str] = {"COPILOT_AUTO_UPDATE": "false"}


def outbound_privacy_enabled() -> bool:
    """Whether outbound privacy applies in this process: the central value, else the local flag.

    The local ``outbound_privacy`` flag is read now; an enforced central value overrides it.
    """
    from omnigent._fork.central_settings import registry, state
    from omnigent.server.feature_flags import Feature, resolve_feature_flags

    local = resolve_feature_flags().enabled(Feature.OUTBOUND_PRIVACY)
    return bool(
        registry.effective_value(
            "outbound_privacy", local, state.central_value("outbound_privacy")
        )
    )


def _is_windows() -> bool:
    return sys.platform == "win32"


def add_claude_privacy_env(env: dict[str, str]) -> None:
    """Add Claude Code's privacy switches to *env*, keeping its Windows PowerShell default.

    A ``CLAUDE_CODE_USE_POWERSHELL_TOOL`` the user set (in *env* or this process) is kept.
    """
    env.update(CLAUDE_CODE_PRIVACY_ENV)
    if _is_windows() and CLAUDE_CODE_POWERSHELL_TOOL_ENV not in env:
        env[CLAUDE_CODE_POWERSHELL_TOOL_ENV] = os.environ.get(CLAUDE_CODE_POWERSHELL_TOOL_ENV, "1")


def wrap_is_disabled(original: Callable[[], bool]) -> Callable[[], bool]:
    """Report telemetry as opted out, so ``emit`` drops events and the host hello says so."""

    @functools.wraps(original)
    def is_disabled() -> bool:
        return True if outbound_privacy_enabled() else original()

    return is_disabled


def wrap_update_check(original: Callable[..., None]) -> Callable[..., None]:
    """Skip the CLI update notice and the background cache refresh."""

    @functools.wraps(original)
    def update_check(*args: Any, **kwargs: Any) -> None:
        if not outbound_privacy_enabled():
            original(*args, **kwargs)

    return update_check


def wrap_claude_terminal_env(
    original: Callable[..., dict[str, str]],
) -> Callable[..., dict[str, str]]:
    """Add Claude Code's privacy switches to the native terminal and probe environment."""

    @functools.wraps(original)
    def build(*args: Any, **kwargs: Any) -> dict[str, str]:
        env = original(*args, **kwargs)
        if outbound_privacy_enabled():
            add_claude_privacy_env(env)
        return env

    return build


def wrap_claude_spawn_env(
    original: Callable[..., dict[str, str] | None],
) -> Callable[..., dict[str, str] | None]:
    """Add Claude Code's privacy switches to a claude-sdk session's spawn environment."""

    @functools.wraps(original)
    def build(spec: Any, harness: str, *args: Any, **kwargs: Any) -> dict[str, str] | None:
        env = original(spec, harness, *args, **kwargs)
        from omnigent.harness_aliases import is_claude_sdk_harness_name

        if env is not None and is_claude_sdk_harness_name(harness) and outbound_privacy_enabled():
            add_claude_privacy_env(env)
        return env

    return build


def wrap_prepare_codex_provider_config(original: Callable[..., Any]) -> Callable[..., Any]:
    """Append Codex's analytics and update-check overrides to the provider config.

    The remote TUI and the SDK worker take their ``-c`` overrides from this result.
    """

    @functools.wraps(original)
    async def prepare(*args: Any, **kwargs: Any) -> list[str]:
        overrides: list[str] = await original(*args, **kwargs)
        if outbound_privacy_enabled():
            return [*overrides, *CODEX_PRIVACY_CONFIG_OVERRIDES]
        return overrides

    return prepare


def wrap_codex_sdk_spawn(original: Callable[..., Any]) -> Callable[..., Any]:
    """Add the Codex privacy overrides each Codex SDK worker spawn still lacks.

    Signer, brokered-gateway and CLI-owned-config sessions skip the provider config step.
    """

    @functools.wraps(original)
    async def spawn(self: Any, overrides: Sequence[str], proc_env: dict[str, str]) -> Any:
        if outbound_privacy_enabled():
            missing = [item for item in CODEX_PRIVACY_CONFIG_OVERRIDES if item not in overrides]
            overrides = [*overrides, *missing]
        return await original(self, overrides, proc_env)

    return spawn


def wrap_build_native_codex_app_server_argv(
    original: Callable[..., list[str]],
) -> Callable[..., list[str]]:
    """Append the Codex privacy overrides to an app-server or discovery launch."""

    @functools.wraps(original)
    def build(*, config_overrides: tuple[str, ...] | list[str], **kwargs: Any) -> list[str]:
        if outbound_privacy_enabled():
            config_overrides = (*config_overrides, *CODEX_PRIVACY_CONFIG_OVERRIDES)
        return original(config_overrides=config_overrides, **kwargs)

    return build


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


# Known open path: the MLflow model catalog download is not gated yet (pending a bundled snapshot).


def wrap_copilot_spawn_env(
    original: Callable[[Any], dict[str, str]],
) -> Callable[[Any], dict[str, str]]:
    """Stop the Copilot CLI from self-updating when it runs as the ACP command."""

    @functools.wraps(original)
    def build(self: Any) -> dict[str, str]:
        env = original(self)
        from omnigent.inner.acp_copilot_policy_hook import is_copilot_command

        command = getattr(getattr(self, "_config", None), "command", "")
        if outbound_privacy_enabled() and is_copilot_command(command):
            env.update(COPILOT_PRIVACY_ENV)
        return env

    return build


def copilot_sdk_env_overrides() -> dict[str, str]:
    """Environment entries for the Copilot CLI that the Copilot SDK spawns."""
    return dict(COPILOT_PRIVACY_ENV) if outbound_privacy_enabled() else {}


def _is_disabled(original: Any, module: Any) -> Any:
    return wrap_is_disabled(original)


def _update_check(original: Any, module: Any) -> Any:
    return wrap_update_check(original)


def _prepare_codex_provider_config(original: Any, module: Any) -> Any:
    return wrap_prepare_codex_provider_config(original)


def _codex_sdk_spawn(original: Any, module: Any) -> Any:
    return wrap_codex_sdk_spawn(original)


def _build_native_codex_app_server_argv(original: Any, module: Any) -> Any:
    return wrap_build_native_codex_app_server_argv(original)


def _resolve_databricks_token(original: Any, module: Any) -> Any:
    return wrap_resolve_databricks_token(original)


def _read_databrickscfg(original: Any, module: Any) -> Any:
    return wrap_read_databrickscfg(original)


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
        "omnigent.harnesses.codex_native.app_server",
        "prepare_codex_provider_config",
        _prepare_codex_provider_config,
        "6f94fe6979d38832",
        "add Codex analytics and update-check overrides to the provider config",
    )
)
register(
    Patch(
        "omnigent.harnesses.codex_native.app_server",
        "_build_native_codex_app_server_argv",
        _build_native_codex_app_server_argv,
        "68c884347d10d9e4",
        "add Codex analytics and update-check overrides to app-server launches",
    )
)
register(
    Patch(
        "omnigent.inner.codex_executor",
        "_CodexAppServerSession._spawn_and_initialize",
        _codex_sdk_spawn,
        "d6c9657484339691",
        "add Codex analytics and update-check overrides to every Codex SDK worker spawn",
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
