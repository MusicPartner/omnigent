"""A runner ignores connection routing that the server says is switched off.

The server drops the routing from the session-init envelope while
``project_connections`` is off (:mod:`omnigent._fork.project_connection_launch`).
A runner that reads the session snapshot instead (no envelope, an expired one,
or an older server) still sees the stored routing labels and selector. Before
acting on them it asks ``/v1/info``: only an explicit ``project_connections:
false`` makes the launch follow upstream; an unreachable server or a missing
answer keeps the routing, so the session never silently leaves an enforced
connection.
"""

from __future__ import annotations

import dataclasses
import functools
import logging
from typing import Any

import httpx

from omnigent._fork.project_connection_launch import is_routed, without_routing
from omnigent.project_connections import MANAGED_CONNECTION_LABEL_KEY, PROJECT_CONNECTION_LABEL_KEY
from omnigent.util.http_retry import wait_out_rate_limits

_logger = logging.getLogger(__name__)
_INFO_TIMEOUT_S = 5.0


async def server_says_connections_off(server_client: httpx.AsyncClient | None) -> bool:
    """Whether the server reports ``project_connections`` explicitly off.

    :param server_client: The runner's server client, or ``None`` (unknown: ``False``).
    """
    if server_client is None:
        return False
    try:
        response = await wait_out_rate_limits(
            lambda: server_client.get("/v1/info", timeout=_INFO_TIMEOUT_S),
            budget_s=_INFO_TIMEOUT_S,
        )
        info = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return False
    features = info.get("features") if isinstance(info, dict) else None
    return isinstance(features, dict) and features.get("project_connections") is False


def wrap_fetch_native_launch_snapshot(original: Any, _module: Any) -> Any:
    """Drop the routing from a fetched snapshot when the server has the feature off."""

    @functools.wraps(original)
    async def fetch(*args: Any, **kwargs: Any) -> dict[str, Any]:
        snapshot = await original(*args, **kwargs)
        labels = snapshot.get("labels")
        if not isinstance(labels, dict) or not is_routed(labels):
            return snapshot
        if not await server_says_connections_off(kwargs.get("server_client")):
            return snapshot
        args_value = snapshot.get("terminal_launch_args")
        launch_args = args_value if isinstance(args_value, list) else None
        kept, stripped = without_routing(labels, launch_args)
        _logger.info("project connections are off on the server; launching without routing")
        return {**snapshot, "labels": kept, "terminal_launch_args": stripped}

    return fetch


def wrap_load_legacy_claude_launch_metadata(original: Any, _module: Any) -> Any:
    """Drop the routing from Claude launch metadata read without an envelope."""

    @functools.wraps(original)
    async def load(server_client: Any, session_id: str, *args: Any, **kwargs: Any) -> Any:
        metadata = await original(server_client, session_id, *args, **kwargs)
        routing = {
            key: value
            for key, value in {
                PROJECT_CONNECTION_LABEL_KEY: metadata.project_connection,
                MANAGED_CONNECTION_LABEL_KEY: metadata.managed_connection,
            }.items()
            if value
        }
        if not routing or not await server_says_connections_off(server_client):
            return metadata
        _, stripped = without_routing(routing, metadata.terminal_launch_args)
        _logger.info("project connections are off on the server; launching without routing")
        return dataclasses.replace(
            metadata,
            project_connection=None,
            managed_connection=None,
            terminal_launch_args=stripped,
        )

    return load
