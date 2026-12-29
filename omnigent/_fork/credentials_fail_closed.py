"""Fail closed on credentials that are configured but empty or unreadable (all platforms).

The checks live in :mod:`omnigent.runtime.strict_secrets`. Each wraps one upstream
callable and reads credentials only through upstream's resolvers.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_WORKFLOW = "omnigent.runtime.workflow"


def _expand_env_vars(original: Any, module: Any) -> Any:
    from omnigent.runtime import strict_secrets

    return strict_secrets.wrap_expand_env_vars(original)


def _resolve_secret(original: Any, module: Any) -> Any:
    from omnigent.runtime import strict_secrets

    return strict_secrets.wrap_resolve_secret(original)


def _expand(original: Any, module: Any) -> Any:
    from omnigent.runtime import strict_secrets

    return strict_secrets.wrap_expand(original)


def _resolve_native_codex_launch(original: Any, module: Any) -> Any:
    from omnigent.runtime import strict_secrets

    return strict_secrets.wrap_resolve_native_codex_launch(original)


def _load_global_auth(original: Any, module: Any) -> Any:
    from omnigent.runtime import strict_secrets

    return strict_secrets.wrap_load_global_auth(original)


def _copilot_spawn_env(original: Any, module: Any) -> Any:
    from omnigent.runtime import strict_secrets

    return strict_secrets.wrap_copilot_spawn_env(original)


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
        "refuse a secret reference that resolves to an empty value, and name a missing one",
    )
)
register(
    Patch(
        "omnigent.onboarding.provider_config",
        "_expand",
        _expand,
        "e4c9826e449ee653",
        "name the variable that a provider's inline key misses",
    )
)
register(
    Patch(
        "omnigent.harnesses.codex_native.app_server",
        "resolve_native_codex_launch",
        _resolve_native_codex_launch,
        "2a3d2d261e40b0fe",
        "name the unreadable key of the provider that is bound to Codex",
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
register(
    Patch(
        _WORKFLOW,
        "_build_copilot_spawn_env",
        _copilot_spawn_env,
        "838be5df21e47612",
        "block a copilot spawn whose configured key is empty or cannot be read",
    )
)
