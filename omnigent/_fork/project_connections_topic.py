"""Registers the project connection patches: routes and session creation (leaves import lazily)."""

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _create_projects_router(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_routes

    return project_connection_routes.wrap_create_projects_router(original, module)


register(
    Patch(
        "omnigent.server.routes.projects",
        "create_projects_router",
        _create_projects_router,
        "75ad6aeac3ee5d9f",
        "mount the project connection routes",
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


def _create_app(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_launch

    return project_connection_launch.wrap_create_app(original, module)


def _session_init_payload(original: Any, module: Any) -> Any:
    from omnigent._fork import project_connection_launch

    return project_connection_launch.wrap_session_init_payload(original, module)


register(
    Patch(
        "omnigent.server.app",
        "create_app",
        _create_app,
        "98c94d62ab9c4dbe",
        "record whether project connections are on for runner launches",
    )
)
# Importers bind the wrapped builder: the patch applies before they import it.
register(
    Patch(
        "omnigent.runner.session_init_protocol",
        "build_runner_session_init_payload",
        _session_init_payload,
        "4ae0a87d7e979480",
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
        "2414c6c8756743bb",
        "a snapshot read ignores routing the server reports off",
    )
)
register(
    Patch(
        _NATIVE_ORCHESTRATION,
        "_load_legacy_claude_launch_metadata",
        _load_legacy_claude_launch_metadata,
        "d30b010c81814fad",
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
        "9de379ad6ae8c237",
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
