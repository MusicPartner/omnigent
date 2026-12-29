"""Tool calls and their results in the conversation that a new agent session gets as text."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

# Half of a 128,000-token window at three bytes a token, the share that the Claude SDK replays.
_MAX_TOOL_BYTES = 128_000 // 2 * 3


def with_tool_details(messages: Sequence[Any]) -> list[Any]:
    """Return *messages* with each tool message as text, without the oldest ones over the limit."""
    kept = []
    left = _MAX_TOOL_BYTES
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") in ("tool_call", "tool_result"):
            content = message.get("content")
            text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            left -= len(text.encode("utf-8", errors="replace"))
            if left < 0:
                continue
            message = {**message, "content": text}
        kept.append(message)
    return kept[::-1]
