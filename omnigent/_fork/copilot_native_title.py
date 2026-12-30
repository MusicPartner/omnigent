"""Native Copilot: the name Copilot gives its session becomes the title of the web's session."""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from typing import Any

from omnigent._fork.patches import Patch, register


def _name_after_a_turn(
    original: Callable[..., Awaitable[None]],
    _module: Any,
) -> Callable[..., Awaitable[None]]:
    import asyncio

    from omnigent._fork.copilot_native_hook_watch import read_workspace
    from omnigent._fork.copilot_native_status import _sessions
    from omnigent._fork.copilot_session_report import post_session_report

    posted: dict[str, str] = {}

    @functools.wraps(original)
    async def post(client: Any, *, session_id: str, terminal: Any) -> None:
        await original(client, session_id=session_id, terminal=terminal)
        session = _sessions.get(session_id)
        if session is None or session.log is None:
            return
        workspace = await asyncio.to_thread(
            read_workspace, session.log[0].parent / "workspace.yaml"
        )
        name = workspace.get("name")
        if isinstance(name, str) and name.strip() and posted.get(session_id) != name:
            posted[session_id] = name
            await post_session_report(client, session_id=session_id, report={"title": name})

    return post


register(
    Patch(
        "omnigent.harnesses.copilot_native.forwarder",
        "_post_external_session_status",
        _name_after_a_turn,
        "5b42bd3aa857d2eb",
        "show the name that Copilot gave the session",
        layer=1,
    )
)
