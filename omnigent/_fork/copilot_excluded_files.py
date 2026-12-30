"""Say where the rule comes from when Copilot refuses a file that an organization excludes.

Copilot names only a "content policy", which reads like one of Omnigent's policies.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from types import ModuleType
from typing import Any

from omnigent._fork.patches import Patch, register

# Copilot's own text, with the file in front of it.
_REFUSED = " is excluded by organization content policy."
_ORIGIN = "The rule is set by your organization on GitHub."


def _with_origin(
    original: Callable[[Any], str | None], _module: ModuleType
) -> Callable[[Any], str | None]:
    @functools.wraps(original)
    def text(result: Any) -> str | None:
        shown = original(result)
        failed = not isinstance(result, dict) or result.get("success") is not True
        return (
            f"{shown} {_ORIGIN}" if shown is not None and failed and _REFUSED in shown else shown
        )

    return text


for _module_name, _function, _print in (
    ("omnigent.inner.copilot_executor", "_unwrap_tool_error", "5b2f462be2ad4b39"),
    ("omnigent.harnesses.copilot_native.forwarder", "_tool_output_text", "39ada7bb29ccadeb"),
):
    register(
        Patch(
            _module_name,
            _function,
            _with_origin,
            _print,
            "a refused file names the organization on GitHub as the source of the rule",
        )
    )
