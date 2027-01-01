"""Register the harnesses' tool vocabularies for :mod:`omnigent.runtime.tool_events`.

Also lets an approval card carry the whole call it asks about, and shows the characters in
it that would make a person read something else than what runs.
"""

from __future__ import annotations

import contextlib
import functools
import json
import re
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
        first = "path" if next(iter(fields), None) == "path" else "command"
        # What such a field of an MCP tool means is the server's to say.
        of_mcp = tool_name.startswith("mcp__")
        texts = (key for key in _COMMAND_KEYS if isinstance(fields.get(key), str))
        named = None if of_mcp else next(texts, None)
        if named and "command" not in fields:
            # The web shows a command only under this name.
            tool_input = fields = {
                "command": fields[named],
                **{key: value for key, value in fields.items() if key != named},
            }
        command = fields.get("command")
        has_command = isinstance(command, str)
        # A command in parts has no one text to show, so its preview is whole instead.
        in_parts = of_mcp or any(
            isinstance(fields.get(key), list) for key in ("command", *_COMMAND_KEYS)
        )
        shown = _MAX_WHOLE_CALL_CHARS if in_parts and not has_command else _PREVIEW_CHARS
        if has_command:
            # Keep a leading path visible; otherwise give the command priority.
            tool_input = {first: tool_input[first], **tool_input}
        try:
            whole = json.dumps(tool_input, ensure_ascii=False)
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
        if not fits and len(sent) > shown:
            # A terminal cannot see the cut, and the web only that of a JSON object.
            update["content_preview"] += " [truncated]"
        return card.model_copy(update=update)

    return _permission_card


def _whole_call_in_question(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    """Show the whole call on a card that the server raises itself, not just its start."""

    @functools.wraps(original)
    def preview(value: Any) -> str:
        with contextlib.suppress(TypeError, ValueError, RecursionError):
            if isinstance(value, dict) and value.keys() >= {"name", "arguments"}:
                whole = json.dumps(value, ensure_ascii=False)
                shown = whole[:_MAX_WHOLE_CALL_CHARS]
                mark = "" if shown == whole else " [truncated]"
                return shown.encode(errors="backslashreplace").decode() + mark
        return original(value)

    return preview


# A retry joins the card of its first attempt only when both show the same text.
for _module_name in (
    "omnigent.server.routes._sessions.orchestration",
    "omnigent.server.routes.sessions.routes_hooks",
):
    register(
        Patch(
            _module_name,
            "_json_preview",
            _whole_call_in_question,
            "b0442c33f1341006",
            "a card of the server shows the whole call that the person decides on",
        )
    )


# Direction controls, invisible characters, and the C0 (but tab, CR and LF), DEL and C1 controls,
# which can move the cursor or clear text in a terminal. Emoji and several scripts need the two
# joiners between their own letters, so those count only next to plain text.
_DISGUISING = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u00ad\u061c\u180e\u200b\u200e\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff"
    r"\U000e0000-\U000e007f]|(?<=[\x00-\x7f])[\u200c\u200d]|[\u200c\u200d](?=[\x00-\x7f])"
)
# Parts of a card the answer must repeat exactly, so they stay as sent.
_ANSWERED_KEYS = ("ask_user_question", "requestedSchema", "url")


def _spelled_out(value: Any) -> Any:
    """*value* with each disguising character written as its code point, e.g. ``<U+202E>``."""
    if isinstance(value, str):
        return _DISGUISING.sub(lambda found: f"<U+{ord(found[0]):04X}>", value)
    if isinstance(value, dict):
        return {_spelled_out(key): _spelled_out(each) for key, each in value.items()}
    if isinstance(value, list):
        return [_spelled_out(each) for each in value]
    return value


def _show_disguised_text(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    """Spell them out on every card: each one, and its copy for a reload, is published here."""

    @functools.wraps(original)
    def publish(conversation_id: str, event: dict[str, Any]) -> Any:
        params = event.get("params")
        if event.get("type") == "response.elicitation_request" and isinstance(params, dict):
            shown = {
                key: each if key in _ANSWERED_KEYS else _spelled_out(each)
                for key, each in params.items()
            }
            preview = params.get("content_preview")
            # The web takes free text of exactly 1024 characters for cut; keep that said.
            if isinstance(preview, str) and len(preview) == 1024:
                if shown["content_preview"] != preview:
                    shown["content_preview"] += " [truncated]"
            event = {**event, "params": shown}
        return original(conversation_id, event)

    return publish


register(
    Patch(
        "omnigent.runtime.session_stream",
        "publish",
        _show_disguised_text,
        "4078a3bcf49f425c",
        "a card shows the command that will run, not how its characters render",
    )
)

register(
    Patch(
        "omnigent.runtime.harnesses._executor_adapter",
        "ExecutorAdapter._permission_card",
        _whole_command_card,
        "1a1d7f22f9d8156b",
        "show a person the whole command they approve",
    )
)
