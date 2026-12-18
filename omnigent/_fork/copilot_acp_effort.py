"""Reasoning effort for the Copilot CLI's model-dependent ACP option."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from types import ModuleType
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.inner.acp_executor import AcpExecutor
    from omnigent.inner.executor import ExecutorConfig, ExecutorError

_HARNESS = "acp:copilot-cli"
_LEVELS = frozenset({"none", "low", "medium", "high", "xhigh", "max"})
_OPTION = "reasoning_effort"


def _efforts(original: Callable[[str | None], frozenset[str] | None], _module: ModuleType):
    def efforts(harness: str | None) -> frozenset[str] | None:
        return _LEVELS if harness == _HARNESS else original(harness)

    return efforts


@dataclass
class _Effort:
    option: dict[str, Any] = field(default_factory=dict)
    defaults: dict[str | None, str] = field(default_factory=dict)


def _initialize(original: Callable, _module: ModuleType):
    from omnigent.inner.acp_copilot_policy_hook import is_copilot_command

    def init(self: Any, *args: Any, **kwargs: Any) -> None:
        original(self, *args, **kwargs)
        self._copilot_effort = _Effort() if is_copilot_command(self._config.command) else None

    return init


def _reset(original: Callable, _module: ModuleType):
    def reset(self: Any) -> None:
        original(self)
        if self._copilot_effort is not None:
            self._copilot_effort = _Effort()

    return reset


def _note_options(original: Callable, _module: ModuleType):
    def note(self: Any, options: object) -> str | None:
        if self._copilot_effort is not None and isinstance(options, list):
            self._copilot_effort.option = next(
                (opt for opt in options if isinstance(opt, dict) and opt.get("id") == _OPTION), {}
            )
        return original(self, options)

    return note


def _turn_options(original: Callable, module: ModuleType):
    def options(self: Any, config: ExecutorConfig | None):
        state = self._copilot_effort
        effort = config.extra.get(_OPTION) if config and config.extra else None
        if state is None or (effort is None and not state.defaults):
            return original(self, config)

        async def configure(session_id: str) -> ExecutorError | None:
            try:
                await apply_effort(self, state, session_id, effort)
            except Exception as exc:  # noqa: BLE001
                detail = module.describe_exception(exc)
                return module.ExecutorError(
                    message=f"Copilot ACP effort selection failed: {detail}",
                    retryable=True,
                    preserve_session=True,
                )
            return None

        return configure

    return options


async def apply_effort(
    executor: AcpExecutor, state: _Effort, session_id: str, effort: object
) -> None:
    from omnigent.inner.acp_executor import _AGENT_METHOD_SET_CONFIG_OPTION, _select_option_values

    option = state.option
    options = option.get("options") if option.get("type") == "select" else None
    levels = [value for value, _ in _select_option_values(options)]
    if effort is not None and effort not in levels:
        offered = ", ".join(levels) or "none (no selectable effort levels)"
        raise ValueError(
            f"This model does not offer reasoning effort {effort!r}. Available levels: {offered}."
        )
    if option.get("type") != "select":
        return
    current = option.get("currentValue")
    if not isinstance(current, str):
        return
    default = state.defaults.setdefault(executor._active_model, current)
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

_EXECUTOR = "omnigent.inner.acp_executor"
register(
    Patch(
        _EXECUTOR,
        "AcpExecutor.__init__",
        _initialize,
        "80593be8fd9335b0",
        "scope effort state to Copilot CLI executors",
    )
)
register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._reset_session_state",
        _reset,
        "a88f5d8bce3981a3",
        "forget effort defaults on session reset",
    )
)
register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._note_config_options",
        _note_options,
        "6b9c559cdf2500e8",
        "track the model's advertised effort levels",
    )
)
register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._turn_options",
        _turn_options,
        "2625d91096d2e9f9",
        "select Copilot effort after the model switch",
    )
)
register(
    Patch(
        "omnigent.server.routes.harnesses",
        "EFFORT_FAMILIES",
        lambda original, _module: (*original, (_HARNESS, "copilot-acp")),
        None,
        "advertise the Copilot effort family even without a server-local picker row",
    )
)
