"""The ``connections`` token scope: manage connections and project bindings, nothing else.

An access token carrying ``scope: connections`` is for an external tool (for
example an LLM connection manager). It may manage managed connections and bind
them to projects. It cannot reach sessions, agents, hosts or runners, so it
cannot start a session or spend through one. Anything not listed is refused,
and the auth layer applies this check instead of the wider delegated allowlist.
"""

from __future__ import annotations

import re

CONNECTIONS_SCOPE = "connections"

_MANAGED = re.compile(r"/v1/managed-connections(/[^/]+)?")
_PROJECT_READ = re.compile(r"/v1/projects(/[^/]+)?")
_PROJECT_BINDING = re.compile(r"/v1/projects/[^/]+/connections/[^/]+")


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
