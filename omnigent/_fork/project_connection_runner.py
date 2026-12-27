"""A runner ignores connection routing that the server says is switched off.

The server drops the routing from the session-init envelope while
``project_connections`` is off (:mod:`omnigent._fork.project_connection_launch`).
A runner that reads the session snapshot instead (no envelope, an expired one,
or an older server) still sees the stored routing labels. Before acting on them
it asks ``/v1/info``: only an explicit ``project_connections: false`` makes the
launch follow upstream; an unreachable server or a missing answer keeps the
routing, so the session never silently leaves an enforced connection.
"""

from __future__ import annotations

import dataclasses
import functools
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import httpx

from omnigent._fork.project_connection_launch import is_routed, without_routing
from omnigent._fork.project_connection_native import ClaudeLaunchPlan
from omnigent.project_connections import ENFORCED_FAMILIES_LABEL_KEY, ENFORCED_FAMILIES_UNREAD
from omnigent.runtime.launch_contributions import TURN_LABEL
from omnigent.util.http_retry import wait_out_rate_limits

_logger = logging.getLogger(__name__)
_INFO_TIMEOUT_S = 5.0
#: How long a turn waits for the project's rule when an earlier one is known.
_NEW_RULE_TIMEOUT_S = 10.0
#: The pause before a Claude start reads its session a second time.
_READ_AGAIN_AFTER_S = 0.5


async def _server_features(server_client: httpx.AsyncClient | None) -> dict[str, Any] | None:
    """The feature list of ``/v1/info``, empty when it names none; ``None`` without an answer."""
    if server_client is None:
        return None
    try:
        response = await wait_out_rate_limits(
            lambda: server_client.get("/v1/info", timeout=_INFO_TIMEOUT_S),
            budget_s=_INFO_TIMEOUT_S,
        )
        info = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None
    if not isinstance(info, dict):
        return None
    features = info.get("features")
    return features if isinstance(features, dict) else {}


async def server_says_connections_off(server_client: httpx.AsyncClient | None) -> bool:
    """Whether the server reports ``project_connections`` explicitly off; unknown is ``False``."""
    features = await _server_features(server_client)
    return features is not None and features.get("project_connections") is False


async def server_may_have_connections(server_client: httpx.AsyncClient | None) -> bool:
    """Whether a session can have a connection: not when the server answers without the feature."""
    features = await _server_features(server_client)
    return features is None or bool(features.get("project_connections"))


def with_known_rule(known: Mapping[str, str], new: Mapping[str, str]) -> Mapping[str, str]:
    """*new* labels; where the server could not read the project, with the rule *known* before."""
    rule = known.get(ENFORCED_FAMILIES_LABEL_KEY)
    if rule is None or new.get(ENFORCED_FAMILIES_LABEL_KEY) != ENFORCED_FAMILIES_UNREAD:
        return new
    return {**new, ENFORCED_FAMILIES_LABEL_KEY: rule}


async def labels_with_rule_of_turn(
    labels: Mapping[str, str],
    turn: Mapping[str, Any],
    read: Callable[[], Awaitable[Mapping[str, str] | None]],
) -> Mapping[str, str]:
    """*labels* with what the session's project enforces at this *turn*.

    The server's message says it. Only a turn without its word asks: one that the runner
    starts itself, or a message of a server that could not read the project. Without an
    answer in time, or when the project is not found, the last known rule stays.

    :raises Exception: When no rule was ever known: the turn could leave an enforced connection.
    """
    known = labels.get(ENFORCED_FAMILIES_LABEL_KEY)
    told = turn.get(ENFORCED_FAMILIES_LABEL_KEY)
    # Without the label the session is in no project; with a connection it follows that one.
    if is_routed(labels) or (known is None and not told):
        return labels
    if isinstance(told, str) and told != ENFORCED_FAMILIES_UNREAD:
        return {**labels, ENFORCED_FAMILIES_LABEL_KEY: told}
    import asyncio

    unknown = known == ENFORCED_FAMILIES_UNREAD
    try:
        async with asyncio.timeout(None if unknown else _NEW_RULE_TIMEOUT_S):
            now = await read()
    except Exception:
        if unknown:
            raise
        _logger.warning("could not read the session; its last known rule stays", exc_info=True)
        return labels
    if now is None:  # no connections on this server any more, or none for this harness
        return {key: text for key, text in labels.items() if key != ENFORCED_FAMILIES_LABEL_KEY}
    if ENFORCED_FAMILIES_LABEL_KEY not in now and known is not None and not unknown:
        return {**now, ENFORCED_FAMILIES_LABEL_KEY: known}  # the project is not found
    now = with_known_rule(labels, now)
    if now.get(ENFORCED_FAMILIES_LABEL_KEY) == ENFORCED_FAMILIES_UNREAD:
        from omnigent._fork.project_connection_enforce import unread_project

        raise unread_project()
    return now


def wrap_fetch_native_launch_snapshot(original: Any, _module: Any) -> Any:
    """Check a native start's project, and drop the routing when the server has the feature off.

    A turn without a session init gets the families the project enforces, as an init has them.
    """
    from omnigent._fork.project_connection_enforce import (
        check_read_session,
        read_enforced_families,
    )

    @functools.wraps(original)
    async def fetch(*args: Any, **kwargs: Any) -> dict[str, Any]:
        snapshot = await original(*args, **kwargs)
        await check_read_session(
            kwargs.get("session_id", ""), snapshot, kwargs.get("server_client")
        )
        labels = snapshot.get("labels")
        if not isinstance(labels, dict) or not is_routed(labels):
            if kwargs.get("runtime_label") != TURN_LABEL:
                return snapshot
            enforced = await read_enforced_families(snapshot, kwargs["server_client"])
            rule = {} if enforced is None else {ENFORCED_FAMILIES_LABEL_KEY: enforced}
            return {**snapshot, "labels": {**(labels or {}), **rule}}
        if not await server_says_connections_off(kwargs.get("server_client")):
            return snapshot
        _logger.info("project connections are off on the server; launching without routing")
        return {**snapshot, "labels": without_routing(labels)}

    return fetch


class _SessionReader:
    """The server client of one session read; keeps the answer for the check after it."""

    def __init__(self, server_client: httpx.AsyncClient) -> None:
        self._client = server_client
        self.session: dict[str, Any] | None = None

    async def get(self, *args: Any, **kwargs: Any) -> httpx.Response:
        response = await self._client.get(*args, **kwargs)
        self.session = response.json() if response.status_code == 200 else None
        return response


def wrap_load_legacy_claude_launch_metadata(original: Any, _module: Any) -> Any:
    """Check a Claude start read without an envelope, and drop routing the server has off.

    A start reads its session a second time when the first read fails: upstream reads it once.
    """
    import asyncio

    from omnigent._fork.project_connection_enforce import check_read_session, starting

    @functools.wraps(original)
    async def load(server_client: Any, session_id: str, *args: Any, **kwargs: Any) -> Any:
        start = starting.get()
        if start is not None and start.claude_metadata is not None:
            return start.claude_metadata  # the start runs on what was checked
        reader = _SessionReader(server_client)
        metadata = await original(reader, session_id, *args, **kwargs)
        if start is not None and reader.session is None:
            await asyncio.sleep(_READ_AGAIN_AFTER_S)
            metadata = await original(reader, session_id, *args, **kwargs)
        await check_read_session(session_id, reader.session, server_client)
        if not metadata.plan.routing or not await server_says_connections_off(server_client):
            return metadata
        _logger.info("project connections are off on the server; launching without routing")
        return dataclasses.replace(metadata, plan=ClaudeLaunchPlan(session_id))

    return load
