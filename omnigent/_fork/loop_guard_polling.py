"""Keep read-only shell polls out of the retry loop window."""

from __future__ import annotations

from functools import wraps
from typing import TYPE_CHECKING

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

    from omnigent.policies.schema import PolicyCallable, PolicyEvent, PolicyResponse


_POLL_ONLY_TOOLS = (
    "read_powershell",  # Copilot CLI (PowerShell)
    "read_bash",  # Copilot CLI (Bash)
    "TaskOutput",  # Claude Code
)


def _wrap_detect_loop(
    original: Callable[..., Callable[[PolicyEvent], PolicyResponse]], _module: ModuleType
) -> Callable[..., PolicyCallable]:
    @wraps(original)
    def factory(*args: int, **kwargs: int) -> PolicyCallable:
        evaluate = original(*args, **kwargs)

        def evaluate_without_polls(event: PolicyEvent) -> PolicyResponse:
            data = event.get("data")
            if event.get("type") == "tool_call" and isinstance(data, dict):
                name = data.get("name")
                arguments = data.get("arguments")
                # Codex write_stdin polls only when it sends no input.
                if name in _POLL_ONLY_TOOLS or (
                    name == "write_stdin"
                    and isinstance(arguments, dict)
                    and arguments.get("chars", "") == ""
                ):
                    return {"result": "ALLOW"}
            return evaluate(event)

        return evaluate_without_polls

    return factory


register(
    Patch(
        "omnigent.policies.builtins.safety",
        "detect_loop",
        _wrap_detect_loop,
        "9ddecff57010e530",
        "keep read-only command output polling out of the retry window",
    )
)
