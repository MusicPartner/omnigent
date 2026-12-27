"""Register the harnesses' tool vocabularies for :mod:`omnigent.runtime.tool_events`.

Also lets an approval card carry the whole command it asks about.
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
# What a preview written here shows of a call, and what upstream's own shows without a mark.
_PREVIEW_CHARS = 1000
_UPSTREAM_PREVIEW_CHARS = 300
# Where a shell call can hold what it runs, besides ``command``: Codex's tools use ``cmd``, and
# ``chars`` for text typed into a running shell; an ACP agent can use any of these.
_COMMAND_KEYS = ("cmd", "commands", "script", "chars", "argv", "args")

for _vocabulary in VOCABULARIES:
    register_vocabulary(_vocabulary)


def _whole_command_card(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    """Send the input of a call with a command, so its card shows that command.

    The web reads the command from the input, or else from a ``Bash(...)`` preview. An ACP
    agent writes the tool name itself, so a name that could pass for a call is left out of
    the preview; the card's message still shows it.
    """

    @functools.wraps(original)
    def _permission_card(
        self: Any, tool_name: str, tool_input: dict[str, Any], **options: Any
    ) -> Any:
        card = original(self, tool_name, tool_input, **options)
        # The card names the product; the policy keeps the name it is stored and matched by.
        if self._harness_label == "GitHub Copilot":
            card = card.model_copy(update={"policy_name": "copilot_sdk_permission"})
        # Codex may send a freeform tool's text instead of an object.
        fields = tool_input if isinstance(tool_input, dict) else {}
        named = next((key for key in _COMMAND_KEYS if isinstance(fields.get(key), str)), None)
        if named and "command" not in fields:
            # The web shows a command only under this name.
            tool_input = fields = {
                "command": fields[named],
                **{key: value for key, value in fields.items() if key != named},
            }
        command = fields.get("command")
        has_command = isinstance(command, str)
        # A command in parts has no one text to show, so its preview is whole instead.
        in_parts = any(isinstance(fields.get(key), list) for key in ("command", *_COMMAND_KEYS))
        shown = _MAX_WHOLE_CALL_CHARS if in_parts and not has_command else _PREVIEW_CHARS
        try:
            # The command goes first, so that a cut preview still shows it.
            whole = json.dumps(
                {"command": command, **tool_input} if has_command else tool_input,
                ensure_ascii=False,
            )
        except (TypeError, ValueError):
            return card
        # A lone surrogate cannot be sent as text, but its JSON escape can.
        sent = whole.encode(errors="backslashreplace").decode()
        fits = has_command and sent == whole and len(whole) <= _MAX_WHOLE_CALL_CHARS
        update: dict[str, Any] = {"tool_name": tool_name, "tool_input": tool_input} if fits else {}
        if "(" in tool_name or (has_command and not fits):
            shown_as = "Bash" if has_command else "Tool"
            update["content_preview"] = f"{shown_as}({sent[:shown]})"
        elif not has_command and len(sent) > _UPSTREAM_PREVIEW_CHARS:
            update["content_preview"] = f"{tool_name}({sent[:shown]})"
        if not has_command and len(sent) > shown:
            # The web cannot see that text which is not a JSON object was cut.
            update["content_preview"] += " [truncated]"
        return card.model_copy(update=update)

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
