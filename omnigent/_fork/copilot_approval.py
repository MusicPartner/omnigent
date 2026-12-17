"""A Copilot SDK refusal belongs to one tool call, not the whole turn."""

from __future__ import annotations

import functools
import secrets
from collections.abc import Awaitable, Callable
from types import ModuleType
from typing import TYPE_CHECKING

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter

COPILOT_PERMISSION_PREFIX = "elicit_copilot_permission_"
_Handler = Callable[["ExecutorAdapter", str, dict[str, object]], Awaitable[bool]]


def _permission_handler(original: _Handler, _module: ModuleType) -> _Handler:
    @functools.wraps(original)
    async def handle(self: ExecutorAdapter, tool_name: str, tool_input: dict[str, object]) -> bool:
        from omnigent.inner.copilot_executor import CopilotExecutor

        if not isinstance(self._executor, CopilotExecutor):
            return await original(self, tool_name, tool_input)
        result = await self._stable_form_elicitation_handler(
            COPILOT_PERMISSION_PREFIX + secrets.token_hex(16),
            self._permission_card(tool_name, tool_input),
        )
        return result.action == "accept"

    return handle


register(
    Patch(
        "omnigent.runtime.harnesses._executor_adapter",
        "ExecutorAdapter._stable_elicitation_handler",
        _permission_handler,
        "e40c0ec1dc0d36e3",
        "return a Copilot SDK permission denial without cancelling sibling requests",
    )
)
