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
from typing import Any, LiteralString, cast

from omnigent.errors import HarnessConfigurationError, OmnigentError
from omnigent.runtime.launch_contributions import replaces_stored_key
from omnigent.util.env_credentials import getenv_with_omnigent_prefix

# ``$VAR`` and ``${VAR}``, the forms upstream's unresolved-reference check knows.
_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
# ``Bearer ${NAME}``, ``https://${NAME}/path`` or ``${NAME}:8080/path``, with no other ``$``.
_TOKEN_OR_HOST = re.compile(
    r"Bearer (\$\{\w+\})|https?://(\$\{\w+\})(?::\d{1,5})?(?:/[^$]*)?"
    r"|(\$\{\w+\}):\d{1,5}(?:/[^$]*)?"
)


class UnreadableKeyError(HarnessConfigurationError):
    """A configured key is empty or cannot be read, so the session does not start.

    As a harness configuration error, its text reaches the person when a start fails.
    """

    title = "This session can't start: a key can't be read."

    def __init__(self, shown: str, *, diagnostic: str | None = None) -> None:
        """
        :param shown: What the person sees: names and remedies, never a value.
        :param diagnostic: The text for the log. A session creation shows it too: no value in it.
        """
        super().__init__(cast(LiteralString, shown), diagnostic=diagnostic)


class UnreadableCodexKeyError(UnreadableKeyError, ValueError):
    """The same for a provider bound to Codex, where upstream's callers expect a ``ValueError``."""


def _empty_error(what: str) -> UnreadableKeyError:
    return UnreadableKeyError(
        f"{what} is set but empty, so the session was not started on another credential. "
        "Set it to the credential's value."
    )


def _unresolved_error(what: str) -> UnreadableKeyError:
    """The refusal without a name: what follows a ``$`` can be a part of a key.

    A session creation shows the whole text of an error, so no diagnostic holds the rest.
    """
    return UnreadableKeyError(
        f"{what} contains a '$' or 'env:' reference that cannot be resolved. "
        "Set the variable or correct the value."
    )


def _names_a_missing_key(ref: str) -> bool:
    """Whether *ref* is only a name, and of nothing that is there.

    Upstream's error about anything else can quote a part of a key that holds a ``$``.
    """
    if ref.startswith("keychain:"):
        return True
    reference = _REFERENCE.fullmatch(f"${ref[4:]}" if ref.startswith("env:") else ref)
    return reference is not None and (
        getenv_with_omnigent_prefix(reference[1] or reference[2]) is None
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
    """Refuse a spec value that references a variable set to an empty value.

    An unset variable is named only when it is the whole value, the token after ``Bearer`` or the
    host of an address, also one with a port: the runner and the server log the error, and what
    follows a ``$`` elsewhere can be a part of a key.
    """

    @functools.wraps(original)
    def expand_env_vars(mapping: dict[str, str]) -> dict[str, str]:
        require_references_filled(mapping)
        expanded: dict[str, str] = {}
        for key, value in mapping.items():
            try:
                expanded |= original({key: value})
            except OmnigentError as exc:
                placed = _TOKEN_OR_HOST.fullmatch(value)
                bare = value.partition("/")[0] if key == "url" else value
                if _names_a_missing_key(next(filter(None, placed.groups())) if placed else bare):
                    raise
                raise OmnigentError(
                    f"Unresolved environment variable in config key {key!r}. Set the variable "
                    "in the environment or correct the value.",
                    code=exc.code,
                ) from None
        return expanded

    return expand_env_vars


def wrap_resolve_secret(original: Callable[[str], str]) -> Callable[[str], str]:
    """Refuse a secret reference that resolves to an empty value, and name a missing one."""

    @functools.wraps(original)
    def resolve_secret(ref: str) -> str:
        try:
            value = original(ref)
        except OmnigentError as exc:
            if not _names_a_missing_key(ref):
                raise _unresolved_error("A key reference in config.yaml") from None
            raise UnreadableKeyError(exc.message) from exc
        return require_secret_value(ref, value)

    return resolve_secret


def wrap_expand(original: Callable[[str, str], str]) -> Callable[[str, str], str]:
    """Name the variable that a provider's inline ``api_key`` or ``base_url`` misses.

    An empty variable in an ``api_key`` is refused like an unset one.
    """

    @functools.wraps(original)
    def expand(key: str, value: str) -> str:
        try:
            expanded = original(key, value)
        except OmnigentError as exc:
            if not _names_a_missing_key(value):
                raise _unresolved_error(key) from None
            raise UnreadableKeyError(exc.message) from exc
        if key.endswith(".api_key"):
            # ``$$`` starts no reference in upstream's expansion.
            for braced, bare in _REFERENCE.findall(value.replace("$$", "")):
                found = getenv_with_omnigent_prefix(braced or bare)
                if found is None or found[1].strip():
                    continue
                if _REFERENCE.fullmatch(value):
                    raise _empty_error(
                        f"Environment variable '${braced or bare}' referenced by {key!r}"
                    )
                raise _unresolved_error(key)
        return expanded

    return expand


def wrap_resolve_native_codex_launch(original: Callable[..., Any]) -> Callable[..., Any]:
    """Name the unreadable key of the provider bound to Codex, which upstream leaves out."""

    @functools.wraps(original)
    def resolve_native_codex_launch(*args: Any, **kwargs: Any) -> Any:
        try:
            return original(*args, **kwargs)
        except ValueError as refused:
            from omnigent.inference_config import (
                load_runtime_inference_config,
                resolve_bound_provider,
            )
            from omnigent.onboarding.provider_config import OPENAI_FAMILY, load_config

            config = load_runtime_inference_config(load_config())
            bound = resolve_bound_provider(config, "codex-native")
            try:
                if bound is not None:
                    bound.family(OPENAI_FAMILY)
            except UnreadableKeyError as reason:
                raise UnreadableCodexKeyError(
                    reason.client_message, diagnostic=f"{refused} {reason}"
                ) from reason
            raise

    return resolve_native_codex_launch


def wrap_load_global_auth(original: Callable[[], Any]) -> Callable[[], Any]:
    """Refuse a global ``auth.api_key`` that expands to an empty value, and name a missing one."""
    from omnigent.spec.types import ApiKeyAuth

    @functools.wraps(original)
    def load_global_auth() -> Any:
        try:
            auth = original()
        except OmnigentError as exc:
            from omnigent.onboarding.provider_config import load_config

            configured = load_config().get("auth")
            key = configured.get("api_key") if isinstance(configured, dict) else None
            if not _names_a_missing_key(str(key)):
                raise _unresolved_error("auth in config.yaml") from None
            raise UnreadableKeyError(exc.message) from exc
        if isinstance(auth, ApiKeyAuth) and not auth.api_key.strip():
            raise _empty_error("The global auth.api_key in config.yaml")
        return auth

    return load_global_auth


def _selected_copilot_provider_problem() -> UnreadableKeyError | None:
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
        return UnreadableKeyError(
            "copilot.backend is 'provider', but copilot.provider names no provider."
        )
    refused = f"The provider {name!r} selected for Copilot cannot be used: "
    try:
        entry = load_providers(config).get(str(name))
    except OmnigentError:
        # The parser's text can quote what stands in the entry.
        return UnreadableKeyError(f"{refused}'providers:' in config.yaml is not valid.")
    else:
        why = (
            "it is not configured under 'providers:'."
            if entry is None
            else "Copilot needs a key, gateway or local provider with an anthropic or openai "
            f"endpoint, and this is a {entry.kind} provider with "
            f"{', '.join(sorted(entry.families)) or 'no'} endpoints."
        )
    return UnreadableKeyError(refused + why)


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
            raise problem from None
        detail = "Check the OS keyring or secrets.json and run setup again."
        if not ref.startswith("keychain:") and isinstance(exc, UnreadableKeyError):
            detail = exc.message
        raise UnreadableKeyError(
            f"The copilot key stored in config.yaml cannot be read. {detail}"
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
