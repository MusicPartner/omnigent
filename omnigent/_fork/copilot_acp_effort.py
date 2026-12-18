"""Reasoning effort for the Copilot CLI's model-dependent ACP option."""

from __future__ import annotations

from collections.abc import Callable
from types import ModuleType
from typing import TYPE_CHECKING

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.inner.acp_executor import AcpExecutor

_HARNESS = "acp:copilot-cli"
_LEVELS = frozenset({"none", "low", "medium", "high", "xhigh", "max"})
_OPTION = "reasoning_effort"


def _efforts(original: Callable[[str | None], frozenset[str] | None], _module: ModuleType):
    def efforts(harness: str | None) -> frozenset[str] | None:
        return _LEVELS if harness == _HARNESS else original(harness)

    return efforts


async def apply_effort(executor: AcpExecutor, session_id: str, effort: object) -> None:
    from omnigent.inner.acp_executor import _AGENT_METHOD_SET_CONFIG_OPTION, _select_option_values

    option = next(
        (opt for opt in executor._session_config_options if opt.get("id") == _OPTION), {}
    )
    options = option.get("options") if option.get("type") == "select" else None
    levels = [value for value, _ in _select_option_values(options)]
    if effort is not None and effort not in levels:
        offered = ", ".join(levels) or "none (no selectable effort levels)"
        raise ValueError(
            f"This model does not offer reasoning effort {effort!r}. Available levels: {offered}."
        )
    if option is None or option.get("type") != "select":
        return
    current = option.get("currentValue")
    if not isinstance(current, str):
        return
    default = executor._effort_defaults.setdefault(executor._active_model, current)
    target = default if effort is None else effort
    if target == current or target not in levels:
        return
    response = await executor._rpc(
        _AGENT_METHOD_SET_CONFIG_OPTION,
        {"sessionId": session_id, "configId": _OPTION, "value": target},
    )
    if "error" in response:
        raise RuntimeError(response["error"].get("message", "Copilot rejected the effort"))
    result = response.get("result")
    if isinstance(result, dict):
        executor._note_config_options(result.get("configOptions"))


register(
    Patch(
        "omnigent.util.reasoning_effort",
        "efforts_for_harness",
        _efforts,
        "f252b0432b4f22ac",
        "validate the scoped Copilot CLI ladder",
    )
)
