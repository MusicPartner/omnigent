"""Session lifecycle wrappers on the server and the runner (every platform)."""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from omnigent._fork.patches import Patch, register


def _launch_runner_on_host(original: Any, module: Any) -> Any:
    from omnigent.server import fork_archived_runner_stop

    return fork_archived_runner_stop.wrap_launch_runner_on_host(original)


register(
    Patch(
        "omnigent.server.routes.sessions",
        "_launch_runner_on_host",
        _launch_runner_on_host,
        "6f61c41c42fb56f3",
        "stop a runner relaunched for an archived session instead of idling for an hour",
    )
)


def _automatic_approval_launch_args(original: Any, module: Any) -> Any:
    def launch_args(body: Any, *, smart_routing: bool, **kwargs: Any) -> Any:
        # An opt-out that also names ``terminal_launch_args: null`` asks for Manual: New Chat
        # sends it for an untouched picker of an agent whose file it can't see. The original
        # keeps a mode the file names, and a plain opt-out still changes nothing.
        manual = smart_routing or (
            body.automatic_approval is False and "terminal_launch_args" in body.model_fields_set
        )
        return original(body, smart_routing=manual, **kwargs)

    return launch_args


register(
    Patch(
        "omnigent.server.routes._sessions.orchestration",
        "_automatic_approval_launch_args",
        _automatic_approval_launch_args,
        "914631653708fdb1",
        "start New Chat's untouched Manual in Manual, unless its agent names a mode",
    )
)


# Until then the message still waits for its runner.
_NOT_ACCEPTED = frozenset({"server_queued", "forward_requested"})
# A terminal records a message well within this time. The runner renews an entry while it holds
# the message back or a turn runs.
_ECHO_S = 30.0


def _has_pending(original: Callable[[str], bool], module: Any) -> Callable[[str], bool]:
    """Do not wait long for the echo of a terminal's own command, such as ``/context``.

    The terminal's program may never record it as a message, and the entry then held up
    ``/clear``, ``/rewind`` and the session list for ten minutes. The text does not say whether
    it is a command: a path or a skill begins with a slash too, so the time decides.
    """

    @functools.wraps(original)
    def has_pending(conversation_id: str) -> bool:
        if not original(conversation_id):
            return False
        with module._lock:
            now, entries = module._now(), module._pending.get(conversation_id, {})
            return any(
                not entry.interrupted
                and (
                    entry.last_delivery_stage in _NOT_ACCEPTED
                    or now - entry.created_at <= _ECHO_S
                    or not module._is_command_entry(entry, claude_commands=False)
                )
                for _, entry in module._active_entries(entries, now)
            )

    return has_pending


register(
    Patch(
        "omnigent.runtime.pending_inputs",
        "has_pending",
        _has_pending,
        "6061feb54afebd23",
        "a terminal command that is never echoed does not hold up /clear and /rewind",
    )
)
