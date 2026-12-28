"""Reasoning effort for the Copilot CLI's model-dependent ACP option."""

from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from types import ModuleType, SimpleNamespace
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register
from omnigent.acp_builtin_agents import COPILOT_CLI, builtin_acp_harness

if TYPE_CHECKING:
    import asyncio

    from omnigent.inner.acp_executor import AcpExecutor
    from omnigent.inner.executor import ExecutorConfig, ExecutorError

logger = logging.getLogger(__name__)

_HARNESS = f"acp:{COPILOT_CLI.slug}"
_LEVELS = frozenset({"none", "low", "medium", "high", "xhigh", "max"})
_OPTION = "reasoning_effort"
_ROW_EFFORTS = "supportedReasoningEfforts"


def _session_harness(original: Callable[..., str | None], _module: ModuleType):
    """Name Copilot ACP, which upstream shortens to ``acp``, from the spec just read."""

    @functools.wraps(original)
    def resolve(conv: Any, *, agent_cache: Any = None, **kwargs: Any) -> str | None:
        from omnigent.runtime import get_agent_cache, workflow

        read: list[Any] = []

        def load_spec(*args: Any, **options: Any) -> Any:
            read.append((agent_cache or get_agent_cache()).load_spec(*args, **options))
            return read[0]

        harness = original(conv, agent_cache=SimpleNamespace(load_spec=load_spec), **kwargs)
        if harness != "acp" or not read:
            return harness
        own = read[0].executor
        sub = conv.sub_agent_name and workflow._find_spec_by_name(read[0], conv.sub_agent_name)
        executor = sub.executor if sub else own
        named = executor.config.get("harness") or own.config.get("harness") or executor.type
        return builtin_acp_harness(named) or harness

    return resolve


def _effort_option(options: object) -> dict[str, Any]:
    return (
        next(
            (opt for opt in options if isinstance(opt, dict) and opt.get("id") == _OPTION),
            {},
        )
        if isinstance(options, list)
        else {}
    )


def _offered_levels(option: dict[str, Any]) -> list[str]:
    from omnigent.inner.acp_executor import _select_option_values

    options = option.get("options") if option.get("type") == "select" else None
    return list(dict.fromkeys(value for value, _ in _select_option_values(options)))


def annotate_model_efforts(
    rows: list[dict[str, object]], model: str | None, option: dict[str, Any]
) -> list[dict[str, object]]:
    levels = [{"reasoningEffort": level} for level in _offered_levels(option) if level in _LEVELS]
    return [{**row, _ROW_EFFORTS: levels} if row["id"] == model else row for row in rows]


def _model_options(original: Callable, _module: ModuleType):
    def options(self: Any) -> list[dict[str, object]]:
        rows = original(self)
        state = self._copilot_effort
        return (
            rows
            if state is None
            else annotate_model_efforts(rows, self._active_model, state.option)
        )

    return options


def _persist_model_options(original: Callable, module: ModuleType):
    def persist(session_id: str, conv: Any, body: Any) -> None:
        cache = module._pushed_model_options_cache
        previous = cache.get(session_id)
        original(session_id, conv, body)
        raw = body.data["models"]
        if not any(isinstance(row, dict) and _ROW_EFFORTS in row for row in raw):
            return
        if (
            conv.labels.get("omnigent.wrapper") is not None
            or module._resolve_harness(conv) != _HARNESS
        ):
            return
        rows = cache[session_id]
        efforts_by_model = {
            row["id"]: [
                {"reasoningEffort": effort["reasoningEffort"]}
                for effort in row[_ROW_EFFORTS]
                if isinstance(effort, dict)
                and isinstance(effort.get("reasoningEffort"), str)
                and effort["reasoningEffort"] in _LEVELS
            ]
            for row in raw
            if isinstance(row, dict)
            and isinstance(row.get("id"), str)
            and isinstance(row.get(_ROW_EFFORTS), list)
        }
        enriched = [
            {**row, _ROW_EFFORTS: efforts_by_model[row["id"]]}
            if row["id"] in efforts_by_model
            else row
            for row in rows
        ]
        if enriched != rows:
            cache[session_id] = enriched
            if rows is previous:
                module._publish_model_options(session_id)

    return persist


def _fetch_model_options(original: Callable, module: ModuleType):
    async def fetch(runner_client: Any, session_id: str, conv: Any, *args: Any, **kwargs: Any):
        rows = await original(runner_client, session_id, conv, *args, **kwargs)
        reported = module._pushed_model_options_cache.get(session_id, [])
        efforts = {row["id"]: row[_ROW_EFFORTS] for row in reported if _ROW_EFFORTS in row}
        if not efforts:
            return rows
        return [
            {**row, _ROW_EFFORTS: efforts[row["id"]]} if row["id"] in efforts else row
            for row in (rows or module._model_options_cache.get(session_id, []))
        ]

    return fetch


def _efforts(original: Callable[[str | None], frozenset[str] | None], _module: ModuleType):
    def efforts(harness: str | None) -> frozenset[str] | None:
        return _LEVELS if builtin_acp_harness(harness) == _HARNESS else original(harness)

    return efforts


@dataclass
class _Effort:
    option: dict[str, Any] = field(default_factory=dict)
    defaults: dict[str | None, str] = field(default_factory=dict)


def _initialize(original: Callable, _module: ModuleType):
    from omnigent.inner.copilot_cli_agent import is_copilot_command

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


def _on_connection(executor: Any) -> bool:
    from omnigent._fork.copilot_routes import _routed_provider

    return _routed_provider(executor) is not None


def _note_options(original: Callable, _module: ModuleType):
    def note(self: Any, options: object) -> str | None:
        if self._copilot_effort is not None and isinstance(options, list):
            from omnigent.inner.copilot_cli_modes import note_mode

            # On a connection Copilot takes a level and never sends it to the gateway.
            self._copilot_effort.option = {} if _on_connection(self) else _effort_option(options)
            note_mode(self, options)
        return original(self, options)

    return note


def _turn_options(original: Callable, module: ModuleType):
    def options(self: Any, config: ExecutorConfig | None):
        state = self._copilot_effort
        effort = config.extra.get(_OPTION) if config and config.extra else None
        if state is None:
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
    from omnigent.inner.acp_executor import _AGENT_METHOD_SET_CONFIG_OPTION

    option = state.option
    levels = _offered_levels(option)
    if not levels:
        # The session keeps its effort when it moves to a model that has none to choose.
        if effort is not None:
            logger.info(
                "model %s has no effort levels; %r not sent", executor._active_model, effort
            )
        return
    if effort is not None and effort not in levels:
        raise ValueError(
            f"This model does not offer reasoning effort {effort!r}. "
            f"Available levels: {', '.join(levels)}."
        )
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
        raise RuntimeError(response["error"].get("message", "GitHub Copilot rejected the effort"))
    result = response.get("result")
    options = result.get("configOptions") if isinstance(result, dict) else None
    executor._note_config_options(options)
    confirmed = _effort_option(options).get("currentValue")
    if confirmed != target:
        detail = f"reported {confirmed!r}" if isinstance(confirmed, str) else "did not confirm it"
        raise ValueError(f"Requested reasoning effort {target!r}, but GitHub Copilot {detail}.")


_NOT_USED = (
    "The reasoning effort set for this session is not used: Copilot ACP does not pass one on to "
    "the project's model connection."
)
_told: set[str] = set()
_posting: set[asyncio.Task[None]] = set()


def _tell_about_effort(original: Callable[..., Awaitable[Any]], _module: ModuleType | None):
    """Say once per session that a stored effort has no effect on a connection.

    The agent's process has no login on the server, so the runner says it, after the turn:
    a note before the answer would look like the turn's outcome.
    """

    @functools.wraps(original)
    async def ready(
        session_id: str, harness: str | None, server_client: Any, turn: Mapping[str, Any]
    ) -> Any:
        import asyncio

        from omnigent._fork import launch_notes

        state = await original(session_id, harness, server_client, turn)
        route = state.route if state is not None else None
        reasoning = turn.get("reasoning")
        if (
            harness == "acp"
            and route is not None
            and route.family == "copilot"
            and isinstance(reasoning, dict)
            and reasoning.get("effort")
            and session_id not in _told
            and (this_turn := asyncio.current_task()) is not None
        ):
            _told.add(session_id)

            def tell(_turn: object) -> None:
                task = asyncio.get_running_loop().create_task(
                    launch_notes.post_note(
                        server_client,
                        session_id,
                        code="copilot_acp_effort_not_used",
                        note=_NOT_USED,
                    )
                )
                _posting.add(task)
                task.add_done_callback(_posting.discard)

            this_turn.add_done_callback(tell)
        return state

    return ready


register(
    Patch(
        "omnigent.runner.app",
        "session_route_ready",
        _tell_about_effort,
        "0009a3724e225637",
        "tell the person that a connection does not use the session's effort",
    )
)
register(
    Patch(
        "omnigent.util.reasoning_effort",
        "efforts_for_harness",
        _efforts,
        "1c3c5677b8cfaca0",
        "validate the scoped Copilot CLI ladder",
    )
)

_EXECUTOR = "omnigent.inner.acp_executor"
register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._model_options",
        _model_options,
        "cfea0187d64e8a79",
        "report the active model's effort choices",
    )
)
register(
    Patch(
        "omnigent.inner.acp_models",
        "_advertised_rows",
        _model_options,
        None,
        "list the active model's effort choices in the launch picker",
    )
)
# Importers bind the wrapped function: the patch applies before they import it.
register(
    Patch(
        "omnigent.server.routes._sessions.helpers",
        "_resolve_harness_impl",
        _session_harness,
        "c9403d41bf78c687",
        "a session on Copilot ACP keeps its own name and so its own effort levels",
    )
)
register(
    Patch(
        "omnigent.server.routes._sessions.helpers",
        "_persist_external_model_options",
        _persist_model_options,
        "25831e2ad105fc71",
        "retain Copilot effort metadata in reported model options",
    )
)
register(
    Patch(
        "omnigent.server.routes._sessions.orchestration",
        "_fetch_model_options",
        _fetch_model_options,
        "f0e64c253b8a4791",
        "keep reported effort when a connection curates the picker rows",
    )
)
register(
    Patch(
        _EXECUTOR,
        "AcpExecutor.__init__",
        _initialize,
        "4b9ef169bfd98fb2",
        "scope effort state to Copilot CLI executors",
    )
)
register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._reset_session_state",
        _reset,
        "403c537741a7dca7",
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
        # Both GitHub Copilot programs take the levels of the picked model.
        lambda original, _module: (
            *original,
            (_HARNESS, "copilot-acp"),
            ("copilot-native", "copilot-acp"),
        ),
        None,
        "advertise the Copilot effort family even without a server-local picker row",
    )
)
