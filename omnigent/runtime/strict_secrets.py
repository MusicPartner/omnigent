"""A credential that is configured but empty or unreadable blocks the session.

Upstream treats an unset variable or a missing keychain entry as an error, but a
variable that is set to an empty value resolved to ``""``, and a stored GitHub
Copilot key that could not be read made the spawn fall back to an inherited one.
Either way the harness ran on a credential nobody chose for it.
These wrappers raise instead, naming the reference that failed; the value itself
never appears in a message.
"""

from __future__ import annotations

import dataclasses
import functools
import os
import re
from collections.abc import Callable, Mapping
from typing import Any

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.runtime.launch_contributions import replaces_stored_key

# ``$VAR`` and ``${VAR}``, the forms upstream's unresolved-reference check knows.
_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def _empty_error(what: str) -> OmnigentError:
    return OmnigentError(
        f"{what} is set but empty, so the session was not started on another credential. "
        "Set it to the credential's value.",
        code=ErrorCode.INVALID_INPUT,
    )


def empty_references(value: str, environ: Mapping[str, str] | None = None) -> list[str]:
    """Names referenced in *value* whose variable is set to an empty or blank value.

    :param value: An unexpanded value, e.g. ``"Bearer ${GITHUB_TOKEN}"``.
    :param environ: The environment the value expands against (defaults to ``os.environ``).
    """
    env = os.environ if environ is None else environ
    names = [braced or bare for braced, bare in _REFERENCE.findall(value)]
    return [name for name in names if name in env and not env[name].strip()]


def require_references_filled(
    mapping: Mapping[str, str], environ: Mapping[str, str] | None = None
) -> None:
    """Raise when a value of *mapping* references a variable that is set but empty.

    :param mapping: Unexpanded values, e.g. ``{"TOKEN": "${GITHUB_TOKEN}"}``.
    :param environ: The environment the values expand against (defaults to ``os.environ``).
    :raises OmnigentError: Naming the first such variable and the key referencing it.
    """
    for key, value in mapping.items():
        empty = empty_references(str(value), environ)
        if empty:
            raise _empty_error(f"Environment variable '${empty[0]}' referenced by {key!r}")


def require_secret_value(ref: str, value: str) -> str:
    """Return *value*, or raise when the secret it was resolved from is empty.

    :param ref: The secret reference, e.g. ``"env:GH_TOKEN"``; named in the error.
    :param value: The resolved value.
    :raises OmnigentError: When *value* is empty or blank.
    """
    if not value.strip():
        raise _empty_error(f"The secret {ref!r}")
    return value


def wrap_expand_env_vars(
    original: Callable[[dict[str, str]], dict[str, str]],
) -> Callable[[dict[str, str]], dict[str, str]]:
    """Refuse a spec value that references a variable set to an empty value."""

    @functools.wraps(original)
    def expand_env_vars(mapping: dict[str, str]) -> dict[str, str]:
        require_references_filled(mapping)
        return original(mapping)

    return expand_env_vars


def wrap_resolve_secret(original: Callable[[str], str]) -> Callable[[str], str]:
    """Refuse a secret reference that resolves to an empty value."""

    @functools.wraps(original)
    def resolve_secret(ref: str) -> str:
        return require_secret_value(ref, original(ref))

    return resolve_secret


def wrap_load_global_auth(original: Callable[[], Any]) -> Callable[[], Any]:
    """Refuse a global ``auth.api_key`` whose reference expands to an empty value."""
    from omnigent.spec.types import ApiKeyAuth

    @functools.wraps(original)
    def load_global_auth() -> Any:
        auth = original()
        if isinstance(auth, ApiKeyAuth) and not auth.api_key.strip():
            raise _empty_error("The global auth.api_key in config.yaml")
        return auth

    return load_global_auth


def _selected_copilot_provider_problem() -> str | None:
    """Say which provider setup selected for Copilot and why the launch refused it.

    :returns: ``None`` when no provider is selected (``copilot.backend`` is not ``provider``).
    """
    from omnigent.onboarding.copilot_auth import COPILOT_BACKEND_PROVIDER, copilot_backend
    from omnigent.onboarding.provider_config import load_config, load_providers

    config: dict[str, Any] = load_config()
    if copilot_backend(config) != COPILOT_BACKEND_PROVIDER:
        return None
    name = config["copilot"].get("provider")
    if not name:
        return "copilot.backend is 'provider', but copilot.provider names no provider."
    try:
        entry = load_providers(config).get(str(name))
    except OmnigentError as exc:
        why = exc.message
    else:
        why = (
            "it is not configured under 'providers:'."
            if entry is None
            else "Copilot needs a key, gateway or local provider with an anthropic or openai "
            f"endpoint, and this is a {entry.kind} provider with "
            f"{', '.join(sorted(entry.families)) or 'no'} endpoints."
        )
    return f"The provider {name!r} selected for Copilot cannot be used: {why}"


def require_copilot_key(spec: Any) -> str | None:
    """Return the stored key a Copilot spawn would use; raise when its key is unusable.

    An explicit ``api_key`` auth must not be empty. With no auth on the spec,
    a key stored through ``omnigent setup`` must
    resolve: the spawn otherwise falls back to an inherited key.

    :param spec: The agent spec being spawned.
    :returns: The stored key that was checked, or ``None`` when the spawn does not depend on one.
    :raises OmnigentError: Naming the auth field or the stored reference.
    """
    from omnigent.onboarding.copilot_auth import copilot_github_token_ref
    from omnigent.onboarding.provider_config import resolve_secret
    from omnigent.runtime.workflow import _copilot_provider
    from omnigent.spec.types import ApiKeyAuth

    auth = spec.executor.auth
    if isinstance(auth, ApiKeyAuth):
        if not auth.api_key.strip():
            raise _empty_error("executor.auth.api_key")
        return None
    if auth is not None or any(replaced("copilot", spec) for replaced in replaces_stored_key):
        return None
    ref = copilot_github_token_ref()
    if ref is None:
        return None
    try:
        return None if _copilot_provider(spec) is not None else resolve_secret(ref)
    except (OmnigentError, OSError, ValueError, AttributeError) as exc:
        if problem := _selected_copilot_provider_problem():
            raise OmnigentError(problem, code=ErrorCode.INVALID_INPUT) from None
        detail = "Check the OS keyring or secrets.json and run setup again."
        if ref.startswith("env:") and isinstance(exc, OmnigentError):
            detail = exc.message
        raise OmnigentError(
            f"The copilot key stored in config.yaml cannot be read. {detail}",
            code=ErrorCode.INVALID_INPUT,
        ) from None


def wrap_copilot_spawn_env(original: Callable[..., Any]) -> Callable[..., Any]:
    """Check the Copilot key before the spawn-env builder can fall back to an inherited one."""
    from omnigent.spec.types import ApiKeyAuth

    @functools.wraps(original)
    def build(spec: Any, *args: Any, **kwargs: Any) -> Any:
        checked_key = require_copilot_key(spec)
        if checked_key is not None:
            # The builder would read the store again, and a key deleted meanwhile would send it
            # to an inherited key or another provider.
            auth = ApiKeyAuth(api_key=checked_key)
            spec = dataclasses.replace(
                spec, executor=dataclasses.replace(spec.executor, auth=auth)
            )
        return original(spec, *args, **kwargs)

    return build
