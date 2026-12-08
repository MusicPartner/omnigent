"""Registers the project connection routes patch (the leaf imports lazily)."""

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
        "d17cd60a47ee4744",
        "mount the project connection routes",
    )
)
