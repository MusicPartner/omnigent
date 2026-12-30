"""Tell the person when a launch of Copilot could not read which MCP servers it has.

A server that the organization manages starts although it was switched off before. Without
Copilot's list nobody knows which these are, so every server that was switched off stays off.

Only the runner can store a note. The SDK's and the ACP agent's process leave a mark in a file
that the runner names for them, and the runner looks for it after the turn.
"""

from __future__ import annotations

import functools
import hashlib
import logging
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from omnigent._fork import launch_notes
from omnigent._fork.copilot_inventory import COPILOT_FAMILY
from omnigent._fork.copilot_native_launch import prepare_launch
from omnigent._fork.patches import Patch, register
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)

_logger = logging.getLogger(__name__)
_MARK_ENV = "OMNIGENT_COPILOT_SERVERS_UNREAD"
_CODE = "copilot_mcp_servers_unread"
_WORKERS = ("copilot", "acp")


def _mark_of(session_id: str) -> Path:
    from omnigent.process_logging import data_dir

    name = hashlib.sha256(session_id.encode()).hexdigest()[:32]
    return data_dir() / "copilot-servers-unread" / name


def switched_off() -> set[str]:
    """The servers that a person switched off for Copilot."""
    from omnigent.mcp_disabled_servers import read_disabled_servers

    return {key.server for key in read_disabled_servers() if key.harness == COPILOT_FAMILY}


def leave_mark(session_id: str | None = None) -> None:
    """Remember for the runner that Copilot's servers could not be listed.

    :param session_id: The session, where the caller is the runner itself.
    """
    path = str(_mark_of(session_id)) if session_id else os.environ.get(_MARK_ENV)
    if not path:
        return
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        # Empty: the note takes the names from Omnigent's own settings.
        Path(path).touch()
    except OSError:
        _logger.warning("could not note that Copilot's servers stay off", exc_info=True)


async def _tell(client: Any, session_id: str) -> None:
    mark = _mark_of(session_id)
    try:
        mark.unlink()
        names = ", ".join(sorted(switched_off()))
    except FileNotFoundError:
        return
    except OSError:
        _logger.warning("could not read which of Copilot's servers stay off", exc_info=True)
        return
    if names:
        await launch_notes.post_note(
            client,
            session_id,
            code=_CODE,
            note="GitHub Copilot did not say which MCP servers your organization manages. So "
            f"every server that is switched off in Settings stays off in this session: {names}. "
            "If your organization needs one of them to run, start a new session.",
            about=names,
        )


async def _after_the_terminals_turn(session_id: str, client: Any, _agent_spec: Any) -> None:
    launch_notes.hold(session_id, _CODE, functools.partial(_tell, client, session_id))


prepare_launch(_after_the_terminals_turn)


def _after_a_workers_turn(original: Callable[..., Awaitable[Any]], _module: Any) -> Any:
    @functools.wraps(original)
    async def ready(session_id: str, harness: str | None, server_client: Any, turn: Any) -> Any:
        if harness in _WORKERS:
            launch_notes.after_this_turn(functools.partial(_tell, server_client, session_id))
        return await original(session_id, harness, server_client, turn)

    return ready


register(
    Patch(
        "omnigent.runner.app",
        "session_route_ready",
        _after_a_workers_turn,
        "0009a3724e225637",
        "tell the person that Copilot's servers could not be listed",
        layer=1,
    )
)


def _name_the_mark(request: LaunchRequest) -> LaunchContribution | None:
    if request.harness not in _WORKERS or not request.session_id:
        return None
    return LaunchContribution(env={_MARK_ENV: str(_mark_of(request.session_id))})


register_launch_contributor(
    LaunchContributor(
        "copilot-servers-note", 63, frozenset({LaunchStage.WORKER_START}), _name_the_mark
    )
)
