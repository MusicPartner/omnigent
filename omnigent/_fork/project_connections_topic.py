"""Registers the project connection patches: session creation and launch (leaves import lazily)."""

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register
from omnigent._fork.server_app import AppStores, ForkServer, ServerPart, register_server_part
from omnigent.server.feature_flags import Feature


def _connection_state(server: ForkServer, app: Any, stores: AppStores) -> None:
    from omnigent._fork import project_connection_launch
    from omnigent.gateway_discovery import gateway_policy_from_config
    from omnigent.project_connections import project_required_from_config

    app.state.project_store = stores.project_store
    # Where a child session's project is found: in its parent's row.
    app.state.conversation_store = stores.conversation_store
    app.state.project_required = project_required_from_config(server.config)
    # The host credential broker looks stores up as ``<provider>_store``.
    connections = stores.managed_connections
    app.state.managed_connections_store = connections
    app.state.managed_connections_client = None
    if connections is not None:
        connections.project_store = stores.project_store
        connections.session_store = stores.conversation_store
        connections.gateway_policy = gateway_policy_from_config(server.config)
        # Gateway reporting headers follow their release flag.
        connections.attribution_headers_enabled = server.feature_flags.enabled(
            Feature.CONNECTION_ATTRIBUTION_HEADERS
        )
    project_connection_launch.configure_server(
        server.feature_flags.enabled(Feature.PROJECT_CONNECTIONS)
    )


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
    if stores.managed_connections is None:
        return
    from omnigent.server.routes.managed_connections import create_managed_connections_router

    app.include_router(
        create_managed_connections_router(
            stores.managed_connections, stores.auth_provider, server.permission_store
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


def _run_copy_dropped_label_keys(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_create

    return project_connection_create.wrap_run_copy_dropped_label_keys(original, module)


_ORCHESTRATION = "omnigent.server.routes._sessions.orchestration"
_FIRE = "omnigent.server.scheduled.fire"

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
        "c2d94f0513010b85",
        "scheduled runs follow the project connection",
    )
)
register(
    Patch(
        _FIRE,
        "run_copy_dropped_label_keys",
        _run_copy_dropped_label_keys,
        "8b405896e9210c16",
        "a run copied from a source session drops the source's routing labels",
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
        "ba29019b9f91d2c8",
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
        "adb1b5817486585d",
        "routed sessions launch as upstream while project connections are off",
    )
)


def _reject_reserved_labels(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_create

    return project_connection_create.wrap_reject_server_reserved_label_seed(original, module)


# Importers bind the wrapped check: the patch applies before they import it.
register(
    Patch(
        "omnigent.server.routes._sessions.helpers",
        "_reject_server_reserved_label_seed",
        _reject_reserved_labels,
        "49cbb3a44703496c",
        "the project connection labels are server-owned",
    )
)


def _policy_label_writes(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_create

    return project_connection_create.wrap_apply_label_writes(original, module)


def _agent_label_seeds(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_create

    return project_connection_create.wrap_seed_and_load_labels(original, module)


register(
    Patch(
        "omnigent.runtime.policies.engine",
        "PolicyEngine.apply_label_writes",
        _policy_label_writes,
        "8ec76c39702f2879",
        "a policy cannot take a session off its project's connection",
    )
)
register(
    Patch(
        "omnigent.runtime.policies.builder",
        "_seed_and_load_labels",
        _agent_label_seeds,
        "ded194a92525d6f1",
        "an agent's label definitions cannot seed the project connection labels",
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
        "bec32e70f0af6549",
        "a snapshot read ignores routing the server reports off",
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
        "509942eab0ef2847",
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
