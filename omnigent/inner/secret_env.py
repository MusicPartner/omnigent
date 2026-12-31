"""Credential variables in a child environment, under every spelling Windows accepts.

Windows looks environment names up case-insensitively: a child that reads
``ANTHROPIC_API_KEY`` also finds ``Anthropic_Api_Key``. Removing or replacing
only the exact spelling would let a differently spelled inherited or configured
value stand in for the credential Omnigent delivers, or survive its removal.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterable, Mapping, MutableMapping
from typing import Any

from omnigent._platform import IS_WINDOWS

#: Proxy and CA variables that can send a session's key through another host.
NETWORK_REDIRECT_ENV = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "NODE_EXTRA_CA_CERTS",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
)


def _case_insensitive(windows: bool | None) -> bool:
    return IS_WINDOWS if windows is None else windows


def _fold(name: str, windows: bool | None) -> str:
    return name.upper() if _case_insensitive(windows) else name


def remove_env_names(
    env: MutableMapping[str, str], names: Iterable[str], *, windows: bool | None = None
) -> None:
    """Remove *names* from *env*, on Windows in every letter case.

    :param env: The child environment, changed in place.
    :param names: Names to remove, e.g. ``["ANTHROPIC_API_KEY"]``.
    :param windows: Whether names are case-insensitive (``None``: this platform).
    """
    wanted = {_fold(name, windows) for name in names}
    for key in [key for key in env if _fold(key, windows) in wanted]:
        del env[key]


def remove_env_prefix(
    env: MutableMapping[str, str], prefix: str, *, windows: bool | None = None
) -> None:
    """Remove every name starting with *prefix*, on Windows in any letter case.

    :param env: The child environment, changed in place.
    :param prefix: A name prefix, e.g. ``"COPILOT_PROVIDER_"``.
    :param windows: Whether names are case-insensitive (``None``: this platform).
    """
    folded = _fold(prefix, windows)
    for key in [key for key in env if _fold(key, windows).startswith(folded)]:
        del env[key]


def set_env_values(
    env: MutableMapping[str, str], values: Mapping[str, str], *, windows: bool | None = None
) -> None:
    """Set *values* in *env*, first removing any other spelling of each name.

    :param env: The child environment, changed in place.
    :param values: The variables to set, e.g. ``{"COPILOT_PROVIDER_API_KEY": key}``.
    :param windows: Whether names are case-insensitive (``None``: this platform).
    """
    remove_env_names(env, values, windows=windows)
    env.update(values)


def drop_other_spellings(
    env: MutableMapping[str, str], names: Iterable[str], *, windows: bool | None = None
) -> None:
    """Keep each of *names* that *env* holds and remove its other spellings.

    :param env: The child environment, changed in place.
    :param names: Names whose exact spelling wins, e.g. ``["ANTHROPIC_AUTH_TOKEN"]``.
    :param windows: Whether names are case-insensitive (``None``: this platform).
    """
    if not _case_insensitive(windows):
        return
    for name in names:
        if name not in env:
            continue
        value = env[name]
        remove_env_names(env, [name], windows=windows)
        env[name] = value


def last_spelling_wins(env: Mapping[str, str], *, windows: bool | None = None) -> dict[str, str]:
    """A copy of *env* keeping, on Windows, only the last-added spelling of each name.

    ``base | overlay`` and ``base.update(overlay)`` add a new spelling from the
    overlay after every inherited name, so the overlay's value is the one kept.

    :param env: A merged child environment, e.g. ``{"GITHUB_TOKEN": a, "github_token": b}``.
    :param windows: Whether names are case-insensitive (``None``: this platform).
    """
    if not _case_insensitive(windows):
        return dict(env)
    last = {_fold(key, windows): key for key in env}
    return {key: value for key, value in env.items() if last[_fold(key, windows)] == key}


def wrap_stdio_client(original: Callable[..., Any]) -> Callable[..., Any]:
    """On Windows, start a stdio MCP server with one spelling of each env name."""

    @functools.wraps(original)
    def stdio_client(server: Any, *args: Any, **kwargs: Any) -> Any:
        env = getattr(server, "env", None)
        if env and _case_insensitive(None):
            server = server.model_copy(update={"env": last_spelling_wins(env)})
        return original(server, *args, **kwargs)

    return stdio_client


def wrap_terminal_pane_environment(
    original: Callable[..., dict[str, str]],
) -> Callable[..., dict[str, str]]:
    """On Windows, apply a pane's unsets and overrides to every spelling of their names."""

    @functools.wraps(original)
    def terminal_pane_environment(
        *, env: Mapping[str, str], env_unset: Iterable[str], **kwargs: Any
    ) -> dict[str, str]:
        unset = list(env_unset)
        result = original(env=env, env_unset=unset, **kwargs)
        # Elsewhere the original already removed the exact names; this changes nothing.
        remove_env_names(result, unset)
        drop_other_spellings(result, env)
        return result

    return terminal_pane_environment
