"""Sessions routed by a project connection launch as upstream while the feature is off.

A session created while ``project_connections`` was on keeps its routing labels
and the ``--profile``/``--settings`` selector in its stored launch args. With the
feature off the runner would still act on them (strip credentials, isolate the
config, ask the key broker, which answers 404) and the session would refuse to
start. The server drops them from the session-init snapshot it sends the runner
instead; the stored session is left alone, so turning the feature back on
restores the routing.
"""

from __future__ import annotations

import dataclasses
import functools
from collections.abc import Mapping, Sequence
from typing import Any

from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    connections_enabled_in,
    split_routing_label,
)
from omnigent.server.feature_flags import Feature

# Set when this process builds the server app; ``None`` in other processes.
_server_enabled: bool | None = None

_SELECTORS = {"codex": ("--profile", "-p"), "claude": ("--settings",)}
_ROUTING_KEYS = (PROJECT_CONNECTION_LABEL_KEY, MANAGED_CONNECTION_LABEL_KEY)


def configure_server(enabled: bool | None) -> None:
    """Record whether this server process has ``project_connections`` on; ``None`` clears it."""
    global _server_enabled
    _server_enabled = enabled


def server_enabled() -> bool | None:
    """This server process's ``project_connections`` state, or ``None`` when unknown."""
    return _server_enabled


def without_selector_args(args: Sequence[str], family: str | None) -> list[str]:
    """Remove the connection's launch selector of *family* from *args*.

    :param args: Stored launch args, e.g. ``["--model", "m", "--profile", "team-a"]``.
    :param family: The routing family, ``"codex"`` (``--profile``/``-p``) or
        ``"claude"`` (``--settings``); any other value removes nothing.
    """
    selectors = _SELECTORS.get(family or "", ())
    kept: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            kept.extend(args[index:])
            break
        if arg in selectors and index + 1 < len(args):
            index += 2
            continue
        if not any(arg.startswith(f"{flag}=") for flag in selectors if flag.startswith("--")):
            kept.append(arg)
        index += 1
    return kept


def is_routed(labels: Mapping[str, str] | None) -> bool:
    """Whether *labels* carry a project connection's routing."""
    return labels is not None and any(key in labels for key in _ROUTING_KEYS)


def without_routing(
    labels: Mapping[str, str], args: Sequence[str] | None
) -> tuple[dict[str, str], list[str] | None]:
    """*labels* and *args* with the connection routing removed.

    :param labels: The session's labels, e.g. ``{"omnigent.project_connection": "codex"}``.
    :param args: The session's stored launch args, or ``None``.
    :returns: The labels without the routing keys and the args without the selector.
    """
    family, _ = split_routing_label(labels.get(PROJECT_CONNECTION_LABEL_KEY))
    kept = {key: value for key, value in labels.items() if key not in _ROUTING_KEYS}
    return kept, without_selector_args(args, family) if args is not None else None


def inert_launch(conversation: Any) -> Any:
    """A copy of *conversation* without its connection routing, or *conversation* itself.

    :param conversation: The session's ``Conversation``.
    """
    if not is_routed(conversation.labels):
        return conversation
    labels, args = without_routing(conversation.labels, conversation.terminal_launch_args)
    return dataclasses.replace(conversation, labels=labels, terminal_launch_args=args)


def wrap_create_app(original: Any, _module: Any) -> Any:
    """Record the app's ``project_connections`` state and the reporting-headers flag."""

    @functools.wraps(original)
    def create_app(*args: Any, **kwargs: Any) -> Any:
        app = original(*args, **kwargs)
        configure_server(connections_enabled_in(app.state))
        # Gateway reporting headers follow their release flag.
        store = getattr(app.state, "managed_connections_store", None)
        flags = getattr(app.state, "feature_flags", None)
        if store is not None and flags is not None:
            enabled = flags.enabled(Feature.CONNECTION_ATTRIBUTION_HEADERS)
            store.attribution_headers_enabled = enabled
        return app

    return create_app


def wrap_session_init_payload(original: Any, _module: Any) -> Any:
    """Send the runner a session without connection routing while the feature is off."""

    @functools.wraps(original)
    def build(conversation: Any, *args: Any, **kwargs: Any) -> Any:
        if _server_enabled is False:
            conversation = inert_launch(conversation)
        return original(conversation, *args, **kwargs)

    return build
