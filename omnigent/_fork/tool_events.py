"""Register the harnesses' tool vocabularies for :mod:`omnigent.runtime.tool_events`.

Also lets an approval card carry a whole command when its preview is cut.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable
from typing import Any

from omnigent._fork.patches import Patch, register
from omnigent.inner.tool_vocabularies import VOCABULARIES
from omnigent.runtime.tool_events import register_vocabulary

# Longest call, in characters of JSON, that a card carries whole.
_MAX_WHOLE_CALL_CHARS = 64 * 1024

for _vocabulary in VOCABULARIES:
    register_vocabulary(_vocabulary)


def _whole_command_card(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    """Add the call to a card whose 300-character preview cuts a command.

    An uncut card stays as it is: the web shows a call that names an edit tool as a diff,
    and the agent chooses that name. So does a card whose call is too long or not JSON.
    """

    @functools.wraps(original)
    def _permission_card(
        self: Any, tool_name: str, tool_input: dict[str, Any], **options: Any
    ) -> Any:
        card = original(self, tool_name, tool_input, **options)
        # Codex may send a freeform tool's text instead of an object.
        if not isinstance(tool_input, dict) or not isinstance(tool_input.get("command"), str):
            return card
        try:
            whole = json.dumps(tool_input, ensure_ascii=False)
        except (TypeError, ValueError):
            return card
        if len(whole) > _MAX_WHOLE_CALL_CHARS or card.content_preview == f"{tool_name}({whole})":
            return card
        return card.model_copy(update={"tool_name": tool_name, "tool_input": tool_input})

    return _permission_card


register(
    Patch(
        "omnigent.runtime.harnesses._executor_adapter",
        "ExecutorAdapter._permission_card",
        _whole_command_card,
        "1a1d7f22f9d8156b",
        "show a person the whole command they approve",
    )
)
