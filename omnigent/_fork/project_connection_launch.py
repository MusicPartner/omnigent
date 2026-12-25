"""Sessions routed by a project connection launch as upstream while the feature is off.

A session created while ``project_connections`` was on keeps its routing labels.
With the feature off the runner would still act on them (strip credentials,
isolate the config, ask the key broker, which answers 404) and the session would
refuse to start. The server drops them from the session-init snapshot it sends
the runner instead; the stored session is left alone, so turning the feature
back on restores the routing.
"""

from __future__ import annotations

import dataclasses
import functools
from collections.abc import Mapping
from typing import Any

from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
)

# Set when this process builds the server app; ``None`` in other processes.
_server_enabled: bool | None = None

_ROUTING_KEYS = (PROJECT_CONNECTION_LABEL_KEY, MANAGED_CONNECTION_LABEL_KEY)


def configure_server(enabled: bool | None) -> None:
    """Record whether this server process has ``project_connections`` on; ``None`` clears it."""
    global _server_enabled
    _server_enabled = enabled


def server_enabled() -> bool | None:
    """This server process's ``project_connections`` state, or ``None`` when unknown."""
    return _server_enabled


def is_routed(labels: Mapping[str, str] | None) -> bool:
    """Whether *labels* carry a project connection's routing."""
    return labels is not None and any(key in labels for key in _ROUTING_KEYS)


def without_routing(labels: Mapping[str, str]) -> dict[str, str]:
    """*labels* without a project connection's routing."""
    return {key: value for key, value in labels.items() if key not in _ROUTING_KEYS}


def inert_launch(conversation: Any) -> Any:
    """A copy of *conversation* without its connection routing, or *conversation* itself.

    :param conversation: The session's ``Conversation``.
    """
    if not is_routed(conversation.labels):
        return conversation
    return dataclasses.replace(conversation, labels=without_routing(conversation.labels))


def wrap_session_init_payload(original: Any, _module: Any) -> Any:
    """Send the runner a session without connection routing while the feature is off."""

    @functools.wraps(original)
    def build(conversation: Any, *args: Any, **kwargs: Any) -> Any:
        if _server_enabled is False:
            conversation = inert_launch(conversation)
        return original(conversation, *args, **kwargs)

    return build
