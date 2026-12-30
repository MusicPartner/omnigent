"""Copilot keeps no memory of its own in a session that has Omnigent's, as Claude Code and Codex.

Two memories would hold separate, possibly conflicting notes, and Copilot's belongs to the GitHub
account. The SDK can switch it off for one session. The CLI has only a setting for every session,
so its two memory tools are taken away: it stores nothing, but can still recall what is there.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from omnigent._fork.copilot_native_launch import HARNESS, current_launch, prepare_launch
from omnigent._fork.patches import Patch, register
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)

_OPTION = "--excluded-tools"
_TOOLS = ("store_memory", "vote_memory")


def has_omnigent_memory(tool_names: Iterable[str]) -> bool:
    """Whether a session with these tools has Omnigent's memory; only some servers can search."""
    from omnigent.spec.types import MEMORY_TOOL_NAMES

    return MEMORY_TOOL_NAMES - {"memory_search"} <= set(tool_names)


def without_memory_tools(args: Sequence[str]) -> str:
    """The option that takes Copilot's memory tools away, beside those that *args* take away."""
    excluded: list[str] = []
    takes_values = False
    for argument in args:
        name, has_value, value = argument.partition("=")
        if name == _OPTION:
            takes_values = not has_value
            excluded += value.split(",")
        elif takes_values and not argument.startswith("-"):
            excluded += argument.split(",")
        else:
            takes_values = False
    return f"{_OPTION}={','.join(dict.fromkeys([*filter(None, excluded), *_TOOLS]))}"


async def _read_choice(session_id: str, server_client: Any, agent_spec: Any) -> None:
    from omnigent.runner.native import orchestration

    # The rule is the same for every terminal; here only its outcome counts.
    own_memory_off, _ = await orchestration._codex_own_memory_launch(
        agent_spec, server_client, session_id=session_id, offer=False
    )
    current_launch.get().own_memory_off = bool(own_memory_off)


def _contribution(request: LaunchRequest) -> LaunchContribution | None:
    launch = current_launch.get(None)
    if request.harness != HARNESS or launch is None or not launch.own_memory_off:
        return None
    return LaunchContribution(args=(without_memory_tools(request.args),))


def _acp_launch(original: Callable[..., Any], _module: Any) -> Any:
    from omnigent.inner.copilot_cli_agent import is_copilot_command
    from omnigent.inner.copilot_sdk_session import _tool_names

    @functools.wraps(original)
    def sandbox_launch(self: Any, spawn_env_names: tuple[str, ...]) -> tuple[str, list[str]]:
        launch_path, argv = original(self, spawn_env_names)
        if is_copilot_command(self._config.command) and has_omnigent_memory(
            _tool_names(self._omnigent_tools)
        ):
            argv = [*argv, without_memory_tools(self._argv[1:])]
        return launch_path, argv

    return sandbox_launch


prepare_launch(_read_choice)
register_launch_contributor(
    LaunchContributor(
        "copilot-own-memory", 65, frozenset({LaunchStage.NATIVE_SESSION}), _contribution
    )
)
register(
    Patch(
        "omnigent.inner.acp_executor",
        "AcpExecutor._sandbox_launch",
        _acp_launch,
        "c6b5d19c3708efad",
        "Copilot CLI (ACP) stores no memories of its own beside Omnigent's",
        layer=1,
    )
)
