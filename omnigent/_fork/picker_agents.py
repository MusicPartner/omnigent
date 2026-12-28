"""Picker agents of the ACP agents hosts advertise, and their models."""

from __future__ import annotations

import functools
from typing import Any

from omnigent._fork.patches import Patch, register
from omnigent._fork.server_app import AppStores, ForkServer, ServerPart, register_server_part


def _install(server: ForkServer, app: Any, stores: AppStores) -> None:  # noqa: ARG001
    from omnigent.server import fork_acp_model_options, fork_picker_agents

    fork_picker_agents.use_app(app)
    if stores.host_store is None:
        return
    from omnigent._fork import acp_names

    acp_names.use_registry(stores.host_registry)
    from omnigent.server.routes import hosts

    app.include_router(
        fork_acp_model_options.build_router(
            hosts,
            host_registry=stores.host_registry,
            host_store=stores.host_store,
            auth_provider=stores.auth_provider,
        ),
        prefix="/v1",
        tags=["hosts"],
    )


async def _seed_host_agents(connection: Any | None) -> None:
    from omnigent.server import fork_picker_agents

    await fork_picker_agents.seed_for_connection(connection)
    if connection is not None:
        from omnigent._fork import acp_names

        acp_names.learn(connection)


def _harnesses_router(original: Any, _module: Any) -> Any:
    from omnigent._fork import acp_names

    return acp_names.wrap_harnesses_router(original)


register(
    Patch(
        "omnigent.server.routes.harnesses",
        "create_harnesses_router",
        _harnesses_router,
        "c871bbd958ae6dc6",
        "a person sees the names that their own hosts give ACP agents",
    )
)


register_server_part(
    ServerPart(
        "host agents",
        50,
        install=_install,
        seed_host_agents=_seed_host_agents,
    )
)


def _default_agents(original: Any, module: Any) -> Any:
    from omnigent.server import fork_picker_agents

    return fork_picker_agents.wrap_ensure_default_agents(original, module)


register(
    Patch(
        "omnigent.server.app",
        "_ensure_default_agents",
        _default_agents,
        "6c71071dbc6aa4e8",
        "keep the stores for host-advertised agents and hide the old headless Copilot row",
    )
)


def _agent_object(original: Any, _module: Any) -> Any:
    from omnigent.server import fork_picker_agents

    return fork_picker_agents.wrap_to_agent_object(original)


register(
    Patch(
        "omnigent.server.routes.builtin_agents",
        "_to_agent_object",
        _agent_object,
        "f2fdfe1f2fcabda9",
        "open a saved default on an agent's former id as that agent",
    )
)


def _agents_router(original: Any, _module: Any) -> Any:
    from omnigent.server import fork_picker_agents

    return fork_picker_agents.wrap_agents_router(original)


register(
    Patch(
        "omnigent.server.routes.builtin_agents",
        "create_builtin_agents_router",
        _agents_router,
        "4d27cf198aefc897",
        "a person is not shown the agents of other people's hosts",
    )
)


def _chat_agent(original: Any, _module: Any) -> Any:
    from omnigent.server import fork_picker_agents

    return fork_picker_agents.wrap_validate_session_agent(original)


# Only where a chat is created: a schedule compares its chats' agent with the one it stored.
register(
    Patch(
        "omnigent.server.routes._sessions.orchestration",
        "validate_session_agent",
        _chat_agent,
        "0b13c1263261e065",
        "create a chat asked for by an agent's shared former id on the agent's own row",
    )
)


def _install_agent(original: Any, _module: Any) -> Any:
    from omnigent.server import fork_picker_agents

    return fork_picker_agents.wrap_install(original)


register(
    Patch(
        "omnigent.server.routes.builtin_agents",
        "install_user_agent",
        _install_agent,
        "1906e4f15fd2791c",
        "an agent of another person's host does not take a name from this person",
    )
)


def _add_agent(original: Any, _module: Any) -> Any:
    from omnigent.server import fork_picker_agents

    return fork_picker_agents.wrap_add_agent(original)


def _role_view(original: Any, _module: Any) -> Any:
    from omnigent.server import fork_picker_agents

    return fork_picker_agents.wrap_role_view(original)


def _role_change(original: Any, _module: Any) -> Any:
    from omnigent.server import fork_picker_agents

    return fork_picker_agents.wrap_role_change(original)


for _attr, _factory, _fingerprint, _reason in (
    (
        "PlacementChoices._add_agent",
        _add_agent,
        "54fd91e13a97d97e",
        "a project role is offered, of the agents hosts added, those of the owner's hosts",
    ),
    (
        "PlacementChoices.view",
        _role_view,
        "086584bd62f82760",
        "a role says when the owner's hosts lack its agent",
    ),
    (
        "PlacementChoices.resolve",
        _role_change,
        "5cecca3c64de5699",
        "a role cannot be saved with an agent the owner's hosts lack",
    ),
):
    register(Patch("omnigent.factory.identity_placement", _attr, _factory, _fingerprint, _reason))


def _schedule_role(original: Any, _module: Any) -> Any:
    from omnigent.server import fork_picker_agents

    return fork_picker_agents.wrap_schedule_role(original)


def _schedule_answer(original: Any, _module: Any) -> Any:
    from omnigent.server import fork_picker_agents

    return fork_picker_agents.wrap_schedule_answer(original)


def _schedule_list(original: Any, _module: Any) -> Any:
    from omnigent.server import fork_picker_agents

    return fork_picker_agents.wrap_schedule_list(original)


for _attr, _factory, _fingerprint in (
    ("scheduled_task_viewer_role", _schedule_role, "7e58efca22a40800"),
    ("_to_response", _schedule_answer, "1fe0f79f5ae2aaca"),
    ("_encoded_task_list", _schedule_list, "c2f94487554544f6"),
):
    register(
        Patch(
            "omnigent.server.routes.scheduled_tasks",
            _attr,
            _factory,
            _fingerprint,
            "name a schedule's agent for a reader who is not offered it",
        )
    )


def _preregister(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def _preregister_agent(agent_dir: Any, agent_store: Any, *args: Any) -> str | None:
        from omnigent.server import fork_picker_agents

        agent_id = original(agent_dir, agent_store, *args)
        fork_picker_agents.reserve_agent(agent_id, agent_store)
        return agent_id

    return _preregister_agent


register(
    Patch(
        "omnigent.cli",
        "_preregister_agent",
        _preregister,
        "a58f6ea71291b81e",
        "a host cannot take over an agent registered with server --agent",
    )
)
