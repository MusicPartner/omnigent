"""The tool allowlist compares a foreign tool under Omnigent's name prefix by its full name.

Upstream drops ``mcp__omnigent__`` before it compares, so a listed ``github__*`` also allowed
``mcp__omnigent__github__<tool>`` of a server named ``omnigent__github``. Omnigent's own tools of
that form reach the policies without the prefix, so a prefixed name with a further ``__`` is
foreign. The policy cannot tell any other prefixed name: it does not know the session's tools.

Only Qwen asks about Omnigent's own tools with the prefix, so its request names them without it.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Awaitable, Callable
from typing import Any

from omnigent._fork.patches import Patch, register


class _WholeName(str):
    """A tool name that keeps its prefix."""

    def removeprefix(self, _prefix: str, /) -> str:
        """Keep the prefix that upstream drops."""
        return self


def _keep_foreign_names(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    @functools.wraps(original)
    def allow_only_tools(**options: Any) -> Any:
        decide = original(**options)

        def evaluate(event: Any) -> Any:
            data = event.get("data")
            name = data.get("name") if isinstance(data, dict) else None
            if isinstance(name, str) and "__" in name.partition(module._OMNIGENT_PREFIX)[2]:
                event = {**event, "data": {**data, "name": _WholeName(name)}}
            return decide(event)

        return evaluate

    return allow_only_tools


def _with_own_names(
    original: Callable[..., Awaitable[bool]], _module: Any
) -> Callable[..., Awaitable[bool]]:
    @functools.wraps(original)
    async def decide(self: Any, params: dict[str, Any]) -> bool:
        call = params.get("toolCall") or {}
        meta = call.get("_meta") or {}
        for tool in self._omnigent_tools:
            # Qwen replaces the characters it does not accept.
            spelled = re.sub(r"\W", "_", f"mcp__omnigent__{tool.get('name')}", flags=re.A)
            if re.sub(r"\W", "_", str(meta.get("toolName")), flags=re.A) == spelled:
                meta = {**meta, "toolName": tool["name"]}
                params = {**params, "toolCall": {**call, "_meta": meta}}
                break
        return await original(self, params)

    return decide


register(
    Patch(
        "omnigent.policies.builtins.tool_allowlist",
        "allow_only_tools",
        _keep_foreign_names,
        "a7c1a9d5ecf71178",
        "do not take another server's tool for one of Omnigent's",
    )
)
register(
    Patch(
        "omnigent.inner.qwen_executor",
        "QwenExecutor._decide_permission",
        _with_own_names,
        "6e4189e9242f99fb",
        "name Omnigent's own tools in Qwen's request as the policies know them",
    )
)
