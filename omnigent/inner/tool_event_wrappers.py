"""Policy input of the Copilot SDK and ACP permission paths, renamed by the registered dialects.

Applied around :func:`omnigent.inner.copilot_executor._permission_policy_input` and
``AcpExecutor._extract_tool_call`` until the executors call the tool-event contract
themselves (:mod:`omnigent.runtime.tool_events`).
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from omnigent.runtime.tool_events import PolicyToolCall, ToolCallEvent, apply_dialects

_PolicyInput = tuple[str, dict[str, Any]]  # type: ignore[explicit-any]


def wrap_permission_policy_input(
    original: Callable[..., _PolicyInput],
) -> Callable[..., _PolicyInput]:
    """Wrap ``_permission_policy_input`` with the registered dialects."""

    @functools.wraps(original)
    def _permission_policy_input(request: Any, **kwargs: Any) -> _PolicyInput:  # type: ignore[explicit-any]
        name, arguments = original(request, **kwargs)
        event = ToolCallEvent(
            "copilot",
            getattr(request, "tool_call_id", None),
            getattr(request, "tool_name", None) or name,
            getattr(request, "kind", None),
            arguments,
            kwargs.get("cwd"),
            "permission_request",
        )
        call = apply_dialects(event, PolicyToolCall(name, arguments))
        return call.name, call.arguments

    return _permission_policy_input


def patch_text_call(params: dict[str, Any], tool_call: _PolicyInput) -> _PolicyInput:  # type: ignore[explicit-any]
    """
    Keep a bare-string ``rawInput`` (an ``apply_patch`` body) as the ``input`` argument.

    The executor reads only a dict ``rawInput``; without this a patch reached the
    policies with no path and ``worktree_guard`` judged it as a write to ``/``.

    :param params: The ``session/request_permission`` params.
    :param tool_call: ``(name, arguments)`` the executor extracted.
    :returns: ``(name, {"input": text})`` for a string ``rawInput``, else ``tool_call``.
    """
    request = params.get("toolCall")
    raw_input = request.get("rawInput") if isinstance(request, dict) else None
    if tool_call[1] or not isinstance(raw_input, str) or not raw_input:
        return tool_call
    return tool_call[0], {"input": raw_input}


def wrap_extract_tool_call(
    original: Callable[[Any, dict[str, Any]], _PolicyInput],  # type: ignore[explicit-any]
) -> Callable[[Any, dict[str, Any]], _PolicyInput]:  # type: ignore[explicit-any]
    """Wrap ``AcpExecutor._extract_tool_call`` with the patch-text fix and the dialects."""

    @functools.wraps(original)
    def _extract_tool_call(self: Any, params: dict[str, Any]) -> _PolicyInput:  # type: ignore[explicit-any]
        name, arguments = patch_text_call(params, original(self, params))
        request = params.get("toolCall")
        request = request if isinstance(request, dict) else {}
        event = ToolCallEvent(
            "acp",
            request.get("toolCallId"),
            request.get("title") or name,
            request.get("kind"),
            arguments,
            None,
            "permission_request",
        )
        call = apply_dialects(event, PolicyToolCall(name, arguments))
        return call.name, call.arguments

    return _extract_tool_call
