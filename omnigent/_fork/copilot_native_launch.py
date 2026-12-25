"""Compose the native Copilot terminal launch and its capability row from fork features.

Upstream builds the launch inline and passes no environment, so the terminal registry is
where features add to it: each registers a launch contributor for ``NATIVE_SESSION``, and with
:func:`prepare_launch` a step that needs the agent spec or the server. A feature that makes a
declared capability untrue calls :func:`replace_capabilities` while its topic imports, before
any module reads the table.
"""

from __future__ import annotations

import dataclasses
import functools
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register
from omnigent.harness_capabilities import Elicitation
from omnigent.runtime import launch_contributions
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)

if TYPE_CHECKING:
    from omnigent.inner.datamodel import TerminalEnvSpec

HARNESS = "copilot-native"
_NO_AUTO_UPDATE = "--no-auto-update"
_replaced_capabilities: dict[str, object] = {}
_preparations: list[Callable[[str, Any, Any], Awaitable[None]]] = []


def replace_capabilities(**fields: object) -> None:
    """Replace *fields* of the harness's declared ``HarnessCapabilities``."""
    _replaced_capabilities.update(fields)


def prepare_launch(step: Callable[[str, Any, Any], Awaitable[None]]) -> None:
    """Await *step* before each launch, for what a contributor cannot fetch itself.

    It gets the session id, the server client and the session's resolved agent spec.
    """
    _preparations.append(step)


# The ``permissionRequest`` hook of the approval plugin shows Copilot's questions as web cards.
replace_capabilities(elicitation=Elicitation.HOOK)


def _contribution(request: LaunchRequest) -> LaunchContribution | None:
    """Keep Copilot's own questions on, and its installed program unchanged while it runs.

    An inherited blanket approval would answer the questions, trust the folder and let a
    repository switch hooks off. An update during a session replaces the program under every
    other session.
    """
    if request.harness != HARNESS:
        return None
    return LaunchContribution(
        env_unset=frozenset({"COPILOT_ALLOW_ALL", "COPILOT_ASSISTED_APPROVAL"}),
        args=() if _NO_AUTO_UPDATE in request.args else (_NO_AUTO_UPDATE,),
    )


register_launch_contributor(
    LaunchContributor("copilot-native", 50, frozenset({LaunchStage.NATIVE_SESSION}), _contribution)
)


def _composed(session_id: str, spec: TerminalEnvSpec) -> TerminalEnvSpec:
    plan = launch_contributions.compose_native(
        LaunchRequest(
            LaunchStage.NATIVE_SESSION,
            HARNESS,
            HARNESS,
            session_id,
            spec.env,
            args=tuple(spec.args),
        )
    )
    env = plan.env or {}
    # The terminal removes ``env_unset`` last, so a name a contributor set must leave it.
    unset = [*spec.env_unset, *sorted(plan.env_unset - env.keys())]
    return dataclasses.replace(spec, env=env, env_unset=unset, args=[*spec.args, *plan.args])


def _launch_required_terminal(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    async def launch(self: Any, *args: Any, **kwargs: Any) -> Any:
        if kwargs.get("resource_role") == module.COPILOT_NATIVE_TERMINAL_ROLE:
            kwargs["spec"] = _composed(kwargs["session_id"], kwargs["spec"])
        return await original(self, *args, **kwargs)

    return launch


def _auto_create_copilot_terminal(original: Any, module: Any) -> Any:  # noqa: ARG001
    @functools.wraps(original)
    async def create(session_id: str, *args: Any, server_client: Any, **kwargs: Any) -> Any:
        await launch_contributions.session_labels_ready(session_id, server_client)
        for step in _preparations:
            await step(session_id, server_client, kwargs.get("agent_spec"))
        return await original(session_id, *args, server_client=server_client, **kwargs)

    return create


def _harness_capabilities(original: Any, module: Any) -> Any:  # noqa: ARG001
    @functools.wraps(original)
    def capabilities() -> dict[str, Any]:
        rows = original()
        if HARNESS in rows:
            rows[HARNESS] = dataclasses.replace(rows[HARNESS], **_replaced_capabilities)
        return rows

    return capabilities


register(
    Patch(
        "omnigent.runner.resource_registry",
        "SessionResourceRegistry.launch_required_terminal",
        _launch_required_terminal,
        "8f38a76b8d4fc452",
        "add each feature's contribution to the native Copilot terminal, in order",
    )
)
register(
    Patch(
        "omnigent.runner.native.orchestration",
        "_auto_create_copilot_terminal",
        _auto_create_copilot_terminal,
        "a39bd663add228a2",
        "a native Copilot launch has the session's labels and what features prepare for it",
    )
)
register(
    Patch(
        "omnigent.harness_plugins",
        "harness_capabilities",
        _harness_capabilities,
        "2b950510943fb88b",
        "declare what the fork's features change about native Copilot",
    )
)
