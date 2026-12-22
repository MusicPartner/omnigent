"""The ``connections`` token scope: manage connections and project bindings, nothing else.

An access token carrying ``scope: connections`` is for an external tool (for
example an LLM connection manager). It may manage managed connections and bind
them to projects. It cannot reach sessions, agents, hosts or runners, so it
cannot start a session or spend through one. Anything not listed is refused,
and the auth layer applies this check instead of the wider delegated allowlist.
"""

from __future__ import annotations

import dataclasses
import functools
import os
import re
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from starlette.requests import HTTPConnection

    from omnigent.server.routes.client_credentials import MachineClientConfig

CONNECTIONS_SCOPE = "connections"
MACHINE_SCOPE_ENV = "OMNIGENT_MACHINE_SCOPE"

_MANAGED = re.compile(r"/v1/managed-connections(/[^/]+)?")
_PROJECT_READ = re.compile(r"/v1/projects(/[^/]+)?")
_PROJECT_BINDING = re.compile(r"/v1/projects/[^/]+/connections/[^/]+")


def machine_scope_from_env(default_scope: str) -> str:
    """Read the authority of the minted tokens.

    :param default_scope: The delegated scope, used when the variable is unset.
    :returns: ``default_scope`` when unset, else the configured scope.
    :raises RuntimeError: If the value is neither ``default_scope`` nor ``connections``.
    """
    scope = os.environ.get(MACHINE_SCOPE_ENV, "").strip().lower() or default_scope
    if scope not in (default_scope, CONNECTIONS_SCOPE):
        raise RuntimeError(
            f"client-credentials: {MACHINE_SCOPE_ENV}={scope!r} must be {default_scope!r} or "
            f"{CONNECTIONS_SCOPE!r}"
        )
    return scope


def wrap_machine_config_from_env(
    original: Callable[[], MachineClientConfig | None],
) -> Callable[[], MachineClientConfig | None]:
    """Give the machine client the scope :data:`MACHINE_SCOPE_ENV` names.

    Checked last and only for a configured client, so an unset grant never reads the variable.
    """

    @functools.wraps(original)
    def from_env() -> MachineClientConfig | None:
        config = original()
        if config is None:
            return None
        return dataclasses.replace(config, scope=machine_scope_from_env(config.scope))

    return from_env


def scope_allows(
    scope: object, request: HTTPConnection, delegated_path_allowed: Callable[[str], bool]
) -> bool:
    """Whether a token restricted to *scope* may make *request*.

    :param scope: The token's ``scope`` claim; anything but ``connections`` is delegated.
    :param request: The HTTP request, or a WebSocket handshake, which has no method.
    :param delegated_path_allowed: The delegated allowlist, for every other scope.
    """
    path = request.url.path
    if scope == CONNECTIONS_SCOPE:
        return connections_scope_allows(getattr(request, "method", "GET"), path)
    return delegated_path_allowed(path)


def connections_scope_allows(method: str, path: str) -> bool:
    """Whether a ``connections``-scoped token may make this request.

    :param method: HTTP method, e.g. ``"PUT"``.
    :param path: Request path, e.g. ``"/v1/projects/p1/connections/claude"``.
    """
    method = method.upper()
    if _MANAGED.fullmatch(path):
        return True
    if method == "GET" and (path == "/health" or _PROJECT_READ.fullmatch(path)):
        return True
    return method in {"GET", "PUT", "DELETE"} and bool(_PROJECT_BINDING.fullmatch(path))
