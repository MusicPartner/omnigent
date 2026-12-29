"""Registers the project connection patches: session creation and launch (leaves import lazily)."""

from __future__ import annotations

import functools
import json
from collections.abc import Iterable
from contextvars import ContextVar
from typing import Any

from omnigent._fork.patches import Patch, register
from omnigent._fork.server_app import AppStores, ForkServer, ServerPart, register_server_part
from omnigent.runtime.launch_contributions import replaces_stored_key
from omnigent.server.feature_flags import Feature


def _connection_state(server: ForkServer, app: Any, stores: AppStores) -> None:
    from omnigent._fork import (
        project_connection_enforce,
        project_connection_launch,
        project_connection_refusal,
    )
    from omnigent.gateway_discovery import gateway_policy_from_config
    from omnigent.managed_connections import build_managed_connections
    from omnigent.project_connections import project_required_from_config

    app.state.project_store = stores.project_store
    # Where a child session's project is found: in its parent's row.
    app.state.conversation_store = stores.conversation_store
    app.state.project_required = project_required_from_config(server.config)
    # The host credential broker looks stores up as ``<provider>_store``.
    # A configured cipher whose key or database is unusable raises here and stops the start:
    # without its connections a server could not enforce any.
    connections = build_managed_connections(stores.conversation_store.storage_location)
    app.state.managed_connections_store = connections
    if connections is not None:
        connections.project_store = stores.project_store
        connections.session_store = stores.conversation_store
        connections.gateway_policy = gateway_policy_from_config(server.config)
    enabled = server.feature_flags.enabled(Feature.PROJECT_CONNECTIONS)
    project_connection_launch.configure_server(enabled)
    project_connection_enforce.configure_stores(stores.project_store, stores.conversation_store)
    project_connection_refusal.configure_key_refusal(connections if enabled else None)
    if enabled:
        from omnigent._fork.project_connection_children import route_existing_children

        route_existing_children(stores.conversation_store)


def _project_connection_routes(server: ForkServer, app: Any, stores: AppStores) -> None:
    if stores.project_store is None:
        return
    from omnigent._fork.project_connection_routes import build_connections_router
    from omnigent.server.routes import projects

    app.include_router(
        build_connections_router(
            projects,
            stores.project_store,
            stores.auth_provider,
            stores.conversation_store,
            server.permission_store,
        ),
        prefix="/v1",
        tags=["projects"],
    )


def _managed_connection_routes(server: ForkServer, app: Any, stores: AppStores) -> None:
    connections = app.state.managed_connections_store
    if connections is None:
        return
    from omnigent.server.routes.managed_connections import create_managed_connections_router

    app.include_router(
        create_managed_connections_router(
            connections, stores.auth_provider, server.permission_store
        ),
        prefix="/v1",
        tags=["managed_connections"],
    )


register_server_part(ServerPart("connection state", 20, install=_connection_state))
register_server_part(ServerPart("project connections", 40, install=_project_connection_routes))
register_server_part(ServerPart("managed connections", 60, install=_managed_connection_routes))

# ``managed_connections.SHARED_OWNER``, spelled out because auth loads without the stores.
SHARED_OWNER_ID = "__omnigent_shared__"
register(
    Patch(
        "omnigent.server.auth",
        "_RESERVED_USERS",
        lambda original, _module: original | {SHARED_OWNER_ID},
        None,
        "nobody signs in under the id that owns the shared connections",
        layer=1,
    )
)


def _persist_uploaded_agent(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_create

    return project_connection_create.wrap_persist_uploaded_agent(original, module)


def _persist_stored_bundle(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_create

    return project_connection_create.wrap_persist_stored_bundle(original, module)


def _scheduled_launch_options(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_create

    return project_connection_create.wrap_scheduled_launch_options(original, module)


def _agents_automation(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    async def execute(
        tool_name: str,
        arguments: str,
        *,
        server_client: Any,
        conversation_id: str | None = None,
        **options: Any,
    ) -> str:
        writes = tool_name in ("sys_scheduled_task_create", "sys_scheduled_task_update")
        if writes and server_client and conversation_id:
            from omnigent._fork.project_connection_enforce import refused_automation

            refusal = await refused_automation(
                tool_name,
                arguments,
                conversation_id,
                server_client,
                guarded=bool(options.get("guarded_task_change")),
            )
            if refusal is not None:
                return json.dumps({"error": f"{tool_name}: {refusal}"})
        return await original(
            tool_name,
            arguments,
            server_client=server_client,
            conversation_id=conversation_id,
            **options,
        )

    return execute


register(
    Patch(
        "omnigent.runner.tool_dispatch",
        "_execute_scheduled_task_tool",
        _agents_automation,
        "97e09b01a27f96ff",
        "an agent's automation does not leave the connection its project requires",
        layer=1,
    )
)


def _run_copy_dropped_label_keys(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_create

    return project_connection_create.wrap_run_copy_dropped_label_keys(original, module)


_ORCHESTRATION = "omnigent.server.routes._sessions.orchestration"
_HELPERS = "omnigent.server.routes._sessions.helpers"
_FIRE = "omnigent.server.scheduled.fire"


def _session_response(original: Any, _module: Any) -> Any:
    from omnigent import project_connection_models

    return project_connection_models.wrap_build_session_response(original)


register(
    Patch(
        _ORCHESTRATION,
        "_build_session_response",
        _session_response,
        "618ca123bea32be2",
        "show the connection's default model where a Copilot session asks for auto",
    )
)
register(
    Patch(
        _ORCHESTRATION,
        "_persist_session_for_uploaded_agent",
        _persist_uploaded_agent,
        "44fbcbca24132a32",
        "uploaded agents follow the project connection",
    )
)
register(
    Patch(
        _ORCHESTRATION,
        "_persist_stored_session_bundle",
        _persist_stored_bundle,
        "ce2d67e05eae8af8",
        "uploaded agents follow the project connection",
    )
)
register(
    Patch(
        _FIRE,
        "_permission_mode_launch_options",
        _scheduled_launch_options,
        "d7414c53f7f052b6",
        "scheduled runs follow the project connection",
    )
)
register(
    Patch(
        _FIRE,
        "run_copy_dropped_label_keys",
        _run_copy_dropped_label_keys,
        "da9c0fbe6b89cd06",
        "a run copied from a source session drops the source's routing labels",
    )
)


def _child_start(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_children

    return project_connection_children.wrap_child_start(original, module)


for _module_name, _attr, _fingerprint in (
    (_HELPERS, "_persist_external_subagent_start", "e0d998fd2bb7ff98"),
    (_HELPERS, "_persist_external_acp_subagent_start", "cefcb1df15ee5b9b"),
    (_ORCHESTRATION, "_persist_external_codex_subagent_start", "df7034283ee9f1d2"),
):
    register(
        Patch(
            _module_name,
            _attr,
            _child_start,
            _fingerprint,
            "a sub-agent that a harness runs itself uses the connection of its session",
        )
    )


def _import_project_resolution(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_move

    return project_connection_move.wrap_import_project_resolution(original, module)


register(
    Patch(
        "omnigent.server.routes.imports",
        "resolve_project_session_create",
        _import_project_resolution,
        "5001bf75bc5a3a91",
        "an import into a project that enforces a connection is refused like a move",
    )
)


def _session_init_payload(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_launch

    return project_connection_launch.wrap_session_init_payload(original, module)


# Importers bind the wrapped builder: the patch applies before they import it.
register(
    Patch(
        "omnigent.runner.session_init_protocol",
        "build_runner_session_init_payload",
        _session_init_payload,
        "62a75617d90ee5e4",
        "routed sessions launch as upstream while project connections are off",
    )
)


def _session_init_payload_with_window(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_enforce

    return project_connection_enforce.wrap_session_init_payload_with_window(original, module)


# Importers bind the wrapped builder: the patch applies before they import it.
register(
    Patch(
        "omnigent.server.session_instructions",
        "session_init_payload_with_window",
        _session_init_payload_with_window,
        "e0072f1701d8b4c7",
        "a starting session tells the runner which connections its project enforces",
    )
)


def _message_to_runner(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_enforce

    return project_connection_enforce.wrap_message_to_runner(original, module)


#: What the message that is being sent to a runner tells it about the project.
rule_of_turn: ContextVar[dict[str, str] | None] = ContextVar("project_rule_of_turn", default=None)


# Here and not in a leaf: a runner loads the wrapped module too, and needs nothing of the server.
def _host_chrome_turn_flag(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def fields() -> dict[str, Any]:
        return {**original(), **(rule_of_turn.get() or {})}

    return fields


_RULE_WITH_EACH_MESSAGE = "a change of what a project enforces counts at the session's next turn"
for _module_name, _attr, _factory, _fingerprint in (
    (_ORCHESTRATION, "_forward_event_to_runner", _message_to_runner, "45d15235821b453a"),
    (
        "omnigent.server.routes._sessions.helpers",
        "_dispatch_skill_slash_command_to_runner",
        _message_to_runner,
        "da99b16a33b1477c",
    ),
    # Both spread these fields into the message, after what the client sent.
    (
        "omnigent.tools.browser_agent_tools",
        "host_chrome_turn_flag",
        _host_chrome_turn_flag,
        "592261765d639404",
    ),
):
    register(Patch(_module_name, _attr, _factory, _fingerprint, _RULE_WITH_EACH_MESSAGE))


def _reject_reserved_labels(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_create

    return project_connection_create.wrap_reject_server_reserved_label_seed(original, module)


# Importers bind the wrapped check: the patch applies before they import it.
register(
    Patch(
        "omnigent.server.routes._sessions.helpers",
        "_reject_server_reserved_label_seed",
        _reject_reserved_labels,
        "c098f28538e8effd",
        "the project connection labels are server-owned",
    )
)


def _reject_policy_label_writes(original: Any, module: Any) -> Any:
    # Imported per call: every `omni` command loads this module, and the import brings FastAPI.
    @functools.wraps(original)
    def reject(keys: Iterable[str]) -> None:
        from omnigent._fork import project_connection_create

        project_connection_create.wrap_reject_policy_label_writes(original, module)(keys)

    return reject


register(
    Patch(
        "omnigent.policy_label_guard",
        "reject_policy_label_writes",
        _reject_policy_label_writes,
        "240b7d34a9573641",
        "neither a policy nor an agent's label definitions touch the project connection labels",
    )
)


def _fetch_native_launch_snapshot(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_runner

    return project_connection_runner.wrap_fetch_native_launch_snapshot(original, module)


def _load_legacy_claude_launch_metadata(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_runner

    return project_connection_runner.wrap_load_legacy_claude_launch_metadata(original, module)


_NATIVE_ORCHESTRATION = "omnigent.runner.native.orchestration"

register(
    Patch(
        _NATIVE_ORCHESTRATION,
        "_fetch_native_launch_snapshot",
        _fetch_native_launch_snapshot,
        "095f152cce66e796",
        "a snapshot read ignores routing the server reports off",
    )
)
register(
    Patch(
        _NATIVE_ORCHESTRATION,
        "_load_legacy_claude_launch_metadata",
        _load_legacy_claude_launch_metadata,
        "c6f748666ce945ff",
        "a snapshot read ignores routing the server reports off",
    )
)


def _launch_claude(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_enforce

    return project_connection_enforce.wrap_native_launch("claude", original, module)


def _launch_codex(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_enforce

    return project_connection_enforce.wrap_native_launch("codex", original, module)


register(
    Patch(
        _NATIVE_ORCHESTRATION,
        "_launch_claude",
        _launch_claude,
        "b7d8bee39bec826b",
        "a Claude terminal does not start outside the connection its project enforces",
    )
)
# Outside the wrap of omnigent_server_names, so this check runs first:
# a refused start switches nothing off and tells nobody that it did.
register(
    Patch(
        _NATIVE_ORCHESTRATION,
        "_launch_codex",
        _launch_codex,
        "bf7c753891bee26f",
        "a Codex terminal does not start outside the connection its project enforces",
        layer=2,
    )
)


def _native_terminal_start_error_payload(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_native, project_connection_refusal

    # A refusal is expected: the runner logs it once, without a stack.
    project_connection_native.quiet_refusal_logs(module._logger)
    return project_connection_refusal.wrap_native_terminal_start_error_payload(original, module)


def _persist_native_terminal_failure(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_refusal

    return project_connection_refusal.wrap_persist_native_terminal_failure(original, module)


register(
    Patch(
        _NATIVE_ORCHESTRATION,
        "_native_terminal_start_error_payload",
        _native_terminal_start_error_payload,
        "7985b3d0a92ae7b2",
        "a refused project connection shows its own message as the start failure, logged "
        "once without a stack",
    )
)
register(
    Patch(
        _ORCHESTRATION,
        "_persist_native_terminal_failure",
        _persist_native_terminal_failure,
        "b7311b26e846a1b7",
        "a native terminal start failure stays on the session as last_task_error",
    )
)


def _native_terminal_failure_from_runner_response(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_refusal

    return project_connection_refusal.wrap_native_terminal_failure_from_runner_response(
        original, module
    )


def _publish_error_event(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_refusal

    return project_connection_refusal.wrap_publish_error_event(original, module)


for _attr, _factory, _fingerprint in (
    (
        "_native_terminal_failure_from_runner_response",
        _native_terminal_failure_from_runner_response,
        "b30133777dfe4c3e",
    ),
    ("_publish_error_event", _publish_error_event, "7247f310bab686bc"),
):
    register(
        Patch(
            _ORCHESTRATION,
            _attr,
            _factory,
            _fingerprint,
            "a start failure keeps its own title, live and after a reload",
        )
    )


def _persist_session_status_error(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_refusal

    return project_connection_refusal.wrap_persist_session_status_error(original, module)


# Importers bind the wrapped function: the patch applies before they import it.
register(
    Patch(
        "omnigent.server.routes._sessions.helpers",
        "_persist_session_status_error_labels",
        _persist_session_status_error,
        "3fb53c8bdcb05aba",
        "a key the gateway refused is named in a note on the session",
    )
)


def _connection_replaces_key(harness: str, spec: Any) -> bool:
    if harness != "copilot":
        return False
    from omnigent.runner.harness_connection import copilot_connection_applies

    return copilot_connection_applies(spec)


replaces_stored_key.append(_connection_replaces_key)


def _copilot_provider(original: Any, _module: Any) -> Any:
    from omnigent.runner import harness_connection

    return harness_connection.wrap_copilot_provider(original)


register(
    Patch(
        "omnigent.runtime.workflow",
        "_copilot_provider",
        _copilot_provider,
        "3dec1aea6797ec60",
        "a session on a project connection ignores the Copilot provider the host is set to use",
    )
)
