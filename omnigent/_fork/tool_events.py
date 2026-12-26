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

for _vocabulary in VOCABULARIES:
    register_vocabulary(_vocabulary)


def _whole_command_card(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    """Add the call to a card whose 300-character preview cuts a command.

    An uncut card stays as it is: the web shows a call that names an edit tool as a diff,
    and the agent chooses that name.
    """

    @functools.wraps(original)
    def _permission_card(
        self: Any, tool_name: str, tool_input: dict[str, Any], **options: Any
    ) -> Any:
        card = original(self, tool_name, tool_input, **options)
        if not isinstance(tool_input.get("command"), str):
            return card
        if card.content_preview == f"{tool_name}({json.dumps(tool_input, ensure_ascii=False)})":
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
