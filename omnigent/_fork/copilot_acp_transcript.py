"""What the chat shows of an ACP agent's updates that the executor leaves out.

ACP names a tool call by a sentence for people, so its card could show neither the command nor
the file. The card gets the name the web knows for the protocol's ``kind``; policies are asked
by the executor's own record of the call, which keeps what the agent sent.
"""

from __future__ import annotations

import functools
import os
from collections.abc import Callable
from types import ModuleType
from typing import Any

from omnigent._fork.patches import Patch, register

_EXECUTOR = "omnigent.inner.acp_executor"
# Executor attribute: the tokens in the context window, as the CLI reported them this turn.
_CONTEXT_TOKENS_ATTR = "_omnigent_context_tokens"
# Executor attribute: the session and the token counts of its last report.
_COUNTED_ATTR = "_omnigent_counted_tokens"
_TOKEN_COUNTS = (
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)
_WARNING = "Warning: "


def card_name(update: dict[str, Any]) -> str | None:
    """The web's name for a tool call whose arguments that card can show, or ``None``."""
    kind, raw = update.get("kind"), update.get("rawInput")
    if not isinstance(raw, dict):
        return None
    if kind == "execute":
        # The shell that the CLI runs, and names in its own record of the call.
        shell = "powershell" if os.name == "nt" else "bash"
        return shell if isinstance(raw.get("command"), str) else None
    if kind not in ("read", "edit") or not isinstance(raw.get("filePath", raw.get("path")), str):
        return None
    whole_file = isinstance(raw.get("content", raw.get("file_text")), str)
    return "write" if kind == "edit" and whole_file else kind


def warning_notice(update: dict[str, Any]) -> str | None:
    """The warning of the CLI itself that came as a piece of the reply, or ``None``.

    The model's text has a message id. A command's answer has none either, so the prefix counts.
    """
    content = update.get("content")
    text = content.get("text") if isinstance(content, dict) else None
    if update.get("messageId") or not isinstance(text, str) or not text.startswith(_WARNING):
        return None
    return text.removeprefix(_WARNING).strip() or None


def _handle_session_update(
    original: Callable[..., list[Any]], module: ModuleType
) -> Callable[..., list[Any]]:
    from omnigent._fork.copilot_session_report import (
        SessionReport,
        acp_report,
        warning_text,
    )
    from omnigent.inner.copilot_cli_agent import drives_copilot_cli

    @functools.wraps(original)
    def handle(self: Any, update: dict[str, Any]) -> list[Any]:
        events = original(self, update)
        kind = update.get("sessionUpdate")
        # Another agent's calls keep the title they have upstream.
        if (
            kind == module._UPDATE_TOOL_CALL
            and drives_copilot_cli(self)
            and (name := card_name(update))
        ):
            for event in events:
                # Omnigent's own tools keep the name their second card is matched by.
                if isinstance(event, module.ToolCallRequest) and event.metadata.get(
                    "internally_executed"
                ):
                    event.name = name
        elif kind == module._UPDATE_USAGE and drives_copilot_cli(self):
            used = update.get("used")
            if isinstance(used, int) and used > 0:
                setattr(self, _CONTEXT_TOKENS_ATTR, used)
        elif (
            kind == module._UPDATE_TOOL_CALL_UPDATE
            and update.get("status") in ("completed", "failed")
            and drives_copilot_cli(self)
        ):
            # The call may have left a command running, or ended one.
            return [*events, SessionReport(commands=True)]
        elif (
            kind == module._UPDATE_AGENT_MESSAGE_CHUNK
            and drives_copilot_cli(self)
            and (notice := warning_notice(update))
        ):
            return [SessionReport(notice=warning_text(notice))]
        elif report := acp_report(update):
            return [*events, report]
        return events

    return handle


def _usage_of_this_turn(self: Any, usage: dict[str, Any]) -> None:
    """Take what earlier turns used out of *usage*.

    Copilot reports a running total. It starts again at zero with each session it opens or
    loads, and a count below the last one shows a version that reports each turn by itself.
    """
    reported = {key: usage[key] for key in _TOKEN_COUNTS if key in usage}
    session = (self._proc, self._session_id)
    counted_session, counted = self.__dict__.get(_COUNTED_ATTR, (None, {}))
    if session == counted_session and all(
        count >= counted.get(key, 0) for key, count in reported.items()
    ):
        usage.update({key: count - counted.get(key, 0) for key, count in reported.items()})
        # A count that this report leaves out goes on from its last known value.
        reported = {**counted, **reported}
    setattr(self, _COUNTED_ATTR, (session, reported))


def _take_cached_out_of_input(usage: dict[str, Any]) -> None:
    """Leave only new input in ``input_tokens``, as the cost calculation expects.

    Copilot counts tokens read from and written to the cache as input. What its total holds on
    top of input and output shows a version that does not.
    """
    cached = usage.get("cache_read_input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)
    sent = usage.get("input_tokens", 0)
    apart = max(usage.get("total_tokens", 0) - sent - usage.get("output_tokens", 0), 0)
    if cached > apart:
        usage["input_tokens"] = max(sent - (cached - apart), 0)


def _usage_with_active_model(original: Callable[..., Any], module: ModuleType) -> Any:  # noqa: ARG001
    from omnigent.inner.copilot_cli_agent import drives_copilot_cli

    @functools.wraps(original)
    def usage_of(self: Any, result: dict[str, Any]) -> dict[str, Any] | None:
        usage = original(self, result)
        if usage is not None and drives_copilot_cli(self):
            _usage_of_this_turn(self, usage)
            _take_cached_out_of_input(usage)
        used = self.__dict__.pop(_CONTEXT_TOKENS_ATTR, None)
        if used is None:
            return usage
        usage = {"model": self._active_model, **(usage or {}), "context_tokens": used}
        # The CLI's own size of the window, which the server takes over the catalog's.
        if window := self._context_window:
            usage["context_window"] = window
        return usage

    return usage_of


register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._handle_session_update",
        _handle_session_update,
        "9dbba36e810af996",
        "show an ACP agent's commands, file reads and edits as such",
    )
)
register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._usage_with_active_model",
        _usage_with_active_model,
        "08e264390b99d1e4",
        "count each token of a Copilot ACP session once, and fill its context ring",
    )
)
