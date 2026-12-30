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
import os
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.harness_capabilities import Elicitation
from omnigent.inner.secret_env import remove_env_names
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
    from omnigent.model_routes import PreparedRoute

HARNESS = "copilot-native"
_SHARED_FOLDERS = ("COPILOT_HOME", "TEMP", "TMP")
_replaced_capabilities: dict[str, dict[str, object]] = {}
_preparations: list[Callable[[str, Any, Any], Awaitable[None]]] = []


@dataclasses.dataclass
class NativeLaunch:
    """One launch: the session as the server has it now, and what the steps found out for it."""

    session: Mapping[str, Any]
    route: PreparedRoute | None = None
    own_memory_off: bool = False


#: The launch in progress, for the steps and for the terminal it ends in.
current_launch: ContextVar[NativeLaunch] = ContextVar("copilot_native_launch")


def replace_capabilities(*, harness: str = HARNESS, **fields: object) -> None:
    """Replace *fields* of the ``HarnessCapabilities`` that *harness* declares."""
    _replaced_capabilities.setdefault(harness, {}).update(fields)


def prepare_launch(step: Callable[[str, Any, Any], Awaitable[None]]) -> None:
    """Await *step* before each launch, for what a contributor cannot fetch itself.

    It gets the session id, the server client and the session's resolved agent spec, and
    can read the session from :data:`current_launch` and set the route there.
    """
    _preparations.append(step)


def _not_supported(message: str) -> OmnigentError:
    # The web shows the text of this code as it is; for others it only names the runner log.
    return OmnigentError(message, code=ErrorCode.HARNESS_NOT_CONFIGURED)


async def _refuse_what_would_be_ignored(
    _session_id: str, _server_client: Any, agent_spec: Any
) -> None:
    """Stop a launch that would leave out the agent's text or its ``os_env`` limits."""
    from omnigent.inner.sandbox import _SPAWN_WRAP_BACKENDS
    from omnigent.runner.native import orchestration

    if agent_spec is None:
        # The runner passes no spec when it cannot read it, for example because the agent asks
        # for egress rules and this host cannot enforce them.
        if current_launch.get().session.get("agent_id"):
            raise _not_supported(
                "GitHub Copilot was not started: this host could not load the agent. Check that "
                "the agent still exists and check its sandbox setting, then try again."
            )
        return
    os_env = orchestration._agent_os_env_from_spec(agent_spec)
    if os_env is None:
        return
    for field in ("fork", "start_in_scratch"):
        if getattr(os_env, field):
            raise _not_supported(
                "The GitHub Copilot terminal does not support the agent setting "
                f"os_env.{field}. Remove it or choose another agent."
            )
    if os_env.sandbox is not None and os_env.sandbox.type in _SPAWN_WRAP_BACKENDS:
        raise _not_supported(
            f"The GitHub Copilot terminal cannot run in the {os_env.sandbox.type} sandbox. Turn "
            "the sandbox off in the agent, lift a policy that forces it (enforce_sandbox), or "
            "choose another agent."
        )


prepare_launch(_refuse_what_would_be_ignored)


# The ``permissionRequest`` hook of the approval plugin shows Copilot's questions as web cards,
# and upstream's bridge answers the folder-trust question with yes.
# The mode of a Factory role is set as every other mode of the terminal.
replace_capabilities(
    elicitation=Elicitation.HOOK, workspace_trust_preanswered=True, factory_role_mode="manual"
)


def _contribution(request: LaunchRequest) -> LaunchContribution | None:
    """Keep Copilot's own questions on.

    An inherited blanket approval would answer the questions, trust the folder and let a
    repository switch hooks off. A sandbox drops most inherited names; the runner reads and
    writes the folders in ``_SHARED_FOLDERS``, so Copilot must use the same ones.
    """
    if request.harness != HARNESS:
        return None
    return LaunchContribution(
        env={name: os.environ[name] for name in _SHARED_FOLDERS if os.environ.get(name)},
        env_unset=frozenset({"COPILOT_ALLOW_ALL", "COPILOT_ASSISTED_APPROVAL"}),
    )


register_launch_contributor(
    LaunchContributor("copilot-native", 50, frozenset({LaunchStage.NATIVE_SESSION}), _contribution)
)


def _composed(session_id: str, spec: TerminalEnvSpec) -> TerminalEnvSpec:
    launch = current_launch.get()
    inherited = dict(spec.env)
    remove_env_names(inherited, spec.env_unset)
    plan = launch_contributions.compose_native(
        LaunchRequest(
            LaunchStage.NATIVE_SESSION,
            HARNESS,
            HARNESS,
            session_id,
            inherited,
            labels=launch.session.get("labels") or {},
            route=launch.route,
            args=tuple(spec.args),
        )
    )
    env = plan.env or {}
    # The terminal removes ``env_unset`` last, so a name a contributor set must leave it.
    unset = dict.fromkeys([*spec.env_unset, *sorted(plan.env_unset)], "")
    remove_env_names(unset, env)
    return dataclasses.replace(
        spec,
        env=env,
        env_unset=list(unset),
        args=[*spec.args, *plan.args],
        # The pane stays after Copilot ends, so its exit status and last words can be read.
        keep_alive_after_exit=True,
    )


def _launch_required_terminal(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    async def launch(self: Any, *args: Any, **kwargs: Any) -> Any:
        if kwargs.get("resource_role") != module.COPILOT_NATIVE_TERMINAL_ROLE:
            return await original(self, *args, **kwargs)
        # Not at the top: loading the patches loads no asyncio.
        import asyncio

        from omnigent._fork.copilot_native_policy import launch_with_policies

        session_id = kwargs["session_id"]
        return await launch_with_policies(
            lambda spec: original(self, *args, **{**kwargs, "spec": spec}),
            self,
            session_id,
            # Off the loop: a contributor may start the CLI.
            await asyncio.to_thread(_composed, session_id, kwargs["spec"]),
            current_launch.get().session.get("labels") or {},
        )

    return launch


def _auto_create_copilot_terminal(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    async def create(
        session_id: str,
        resource_registry: Any,
        publish_event: Any,
        *,
        server_client: Any,
        ensure_comment_relay: Any = None,
        agent_spec: Any = None,
        **options: Any,
    ) -> Any:
        from omnigent._fork.copilot_native_policy import start_relay

        # Read at each launch: the init's labels can be older than a relaunch.
        session = await module._fetch_native_launch_snapshot(
            server_client=server_client, session_id=session_id, runtime_label="GitHub Copilot"
        )
        token = current_launch.set(NativeLaunch(session))
        try:
            for step in _preparations:
                await step(session_id, server_client, agent_spec)
            relay = ensure_comment_relay if server_client is not None else None
            await start_relay(session_id, resource_registry, publish_event, relay)
            return await original(
                session_id,
                resource_registry,
                publish_event,
                server_client=server_client,
                ensure_comment_relay=ensure_comment_relay,
                agent_spec=agent_spec,
                **options,
            )
        finally:
            current_launch.reset(token)

    return create


def _harness_capabilities(original: Any, module: Any) -> Any:  # noqa: ARG001
    @functools.wraps(original)
    def capabilities() -> dict[str, Any]:
        rows = original()
        for harness, fields in _replaced_capabilities.items():
            if harness in rows:
                rows[harness] = dataclasses.replace(rows[harness], **fields)
        return rows

    return capabilities


register(
    Patch(
        "omnigent.runner.resource_registry",
        "SessionResourceRegistry.launch_required_terminal",
        _launch_required_terminal,
        "8f38a76b8d4fc452",
        "native Copilot starts with each feature's contribution, and never without the policies",
    )
)
register(
    Patch(
        "omnigent.runner.native.orchestration",
        "_auto_create_copilot_terminal",
        _auto_create_copilot_terminal,
        "a39bd663add228a2",
        "a native Copilot launch has the session's labels, what features prepare, and the relay",
    )
)
register(
    Patch(
        "omnigent.harness_plugins",
        "harness_capabilities",
        _harness_capabilities,
        "2b950510943fb88b",
        "declare what the fork's features change about Copilot",
    )
)
