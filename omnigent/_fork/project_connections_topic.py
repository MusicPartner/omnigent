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
        "45b431986ceed8ec",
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
        "bed7d9069e11bc35",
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
        "2ee259656e80b07c",
        "record whether project connections are on for runner launches",
    )
)
# Importers bind the wrapped builder: the patch applies before they import it.
register(
    Patch(
        "omnigent.runner.session_init_protocol",
        "build_runner_session_init_payload",
        _session_init_payload,
        "6839d6f758226636",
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
        "45c3e97bac047ae6",
        "the project connection labels are server-owned",
    )
)
