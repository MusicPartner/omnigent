"""Fail closed on credentials that are configured but empty or unreadable (all platforms).

The checks live in :mod:`omnigent.runtime.strict_secrets`; the Windows spelling
rules for child environments live in :mod:`omnigent.inner.secret_env`.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.central_settings import registry
from omnigent._fork.patches import Patch, register
from omnigent.server.feature_flags import Feature

_WORKFLOW = "omnigent.runtime.workflow"


def _expand_env_vars(original: Any, module: Any) -> Any:
    from omnigent.runtime import strict_secrets

    return strict_secrets.wrap_expand_env_vars(original)


def _resolve_secret(original: Any, module: Any) -> Any:
    from omnigent.runtime import strict_secrets

    return strict_secrets.wrap_resolve_secret(original)


def _load_global_auth(original: Any, module: Any) -> Any:
    from omnigent.runtime import strict_secrets

    return strict_secrets.wrap_load_global_auth(original)


def _spawn_env(harness: str) -> Any:
    def factory(original: Any, module: Any) -> Any:
        from omnigent.runtime import strict_secrets

        if harness == "copilot":
            from omnigent._fork.copilot_sdk import wrap_spawn_env

            original = wrap_spawn_env(original)
        return strict_secrets.wrap_harness_spawn_env(harness)(original)

    factory.__qualname__ = f"_spawn_env_{harness}"
    return factory


def _terminal_pane_environment(original: Any, module: Any) -> Any:
    from omnigent.inner import secret_env

    return secret_env.wrap_terminal_pane_environment(original)


def _stdio_client(original: Any, module: Any) -> Any:
    from omnigent.inner import secret_env

    return secret_env.wrap_stdio_client(original)


register(
    Patch(
        "omnigent.spec.parser",
        "expand_env_vars",
        _expand_env_vars,
        "e0816687982a8713",
        "refuse a spec value that references a variable set to an empty value",
    )
)
register(
    Patch(
        "omnigent.onboarding.provider_config",
        "resolve_secret",
        _resolve_secret,
        "e6ba0b4d79999f4a",
        "refuse a secret reference that resolves to an empty value",
    )
)
register(
    Patch(
        _WORKFLOW,
        "_load_global_auth",
        _load_global_auth,
        "fecd19fc9ebe43d4",
        "refuse a global auth.api_key that expands to an empty value",
    )
)
for _harness, _builder, _fingerprint in (
    ("cursor", "_build_cursor_spawn_env", "4f9e03905e898532"),
    ("copilot", "_build_copilot_spawn_env", "838be5df21e47612"),
    ("antigravity", "_build_antigravity_spawn_env", "8bc7c18770dec08e"),
    ("openai_agents", "_build_openai_agents_sdk_spawn_env", "3c2dd233ceb4bdc2"),
):
    register(
        Patch(
            _WORKFLOW,
            _builder,
            _spawn_env(_harness),
            _fingerprint,
            f"block a {_harness} spawn whose configured key is empty or cannot be read",
        )
    )
register(
    Patch(
        "omnigent.inner.terminal",
        "terminal_pane_environment",
        _terminal_pane_environment,
        "ad281d62296d6905",
        "on Windows, unset and override every spelling of a pane's credential names",
    )
)
register(
    Patch(
        "omnigent.tools.mcp",
        "stdio_client",
        _stdio_client,
        "f7a05f63ab657fb3",
        "on Windows, start a stdio MCP server with the spec's spelling of each env name",
    )
)
registry.register(
    registry.CentralSetting(
        name="credentials_fail_closed",
        title="Fail closed on unreadable credentials",
        description=(
            "Block a Cursor, Copilot or Antigravity session whose stored key cannot be read, "
            "instead of running it on an inherited key."
        ),
        feature=Feature.CREDENTIALS_FAIL_CLOSED,
        default_value=True,
        allowed_values=(True,),
        stricter_locally=True,
        applies=registry.APPLIES_NEW_SESSIONS,
        env_var="OMNIGENT_SERVER_CREDENTIALS_FAIL_CLOSED",
        resolve=registry.resolve_stricter_or_local,
        order=40,
    )
)
