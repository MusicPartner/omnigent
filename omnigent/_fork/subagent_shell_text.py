"""An agent's assignment to its sub-agent never runs as a shell command.

A chat message that starts with ``!`` is a shell command in Claude Code and Codex, and no
tool policy sees it. People may use that; an agent could use it to get past its policies.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from types import ModuleType

from omnigent._fork.patches import Patch, register

_PREFIX = "[Message from the parent session]\n"


def _assignment_is_text(
    original: Callable[[dict[str, object]], str | None], _module: ModuleType
) -> Callable[[dict[str, object]], str | None]:
    @wraps(original)
    def message_from_args(args: dict[str, object]) -> str | None:
        message = original(args)
        if message is not None and message.lstrip().startswith("!"):
            return _PREFIX + message
        return message

    return message_from_args


register(
    Patch(
        "omnigent.runner.tool_dispatch",
        "_subagent_message_from_args",
        _assignment_is_text,
        "3ef220380bfc22c6",
        "send a sub-agent assignment that starts with `!` as text, not as a shell command",
    )
)
