"""Managed connection authorization for unfiled children."""

import pytest

from omnigent.project_connections import MANAGED_CONNECTION_LABEL_KEY, PROJECT_CONNECTION_LABEL_KEY
from tests.server.test_managed_connection_broker import (
    BODY,
    H1,
    H2,
    LEVEL_OWNER,
    World,
    _binding,
)


@pytest.mark.parametrize(
    ("parent_owner", "parent_host", "filed", "allowed"),
    [
        ("owner", H1, False, True),
        ("other", H1, False, False),
        ("owner", H2, False, False),
        ("owner", H1, True, False),
    ],
)
async def test_child_project_binding(
    runtime_init: None,
    db_uri: str,
    parent_owner: str,
    parent_host: str,
    filed: bool,
    allowed: bool,
) -> None:
    world = World(db_uri)
    connection = world.service.create(BODY, user_id="owner", allow_shared=False)
    project = world.project("owner", _binding(connection.id))
    parent = world.session(parent_owner, parent_host, project)
    child = world.sessions.create_conversation(
        host_id=H1,
        workspace="/work",
        parent_conversation_id=parent,
        project_id=world.project("owner") if filed else None,
        labels={
            PROJECT_CONNECTION_LABEL_KEY: "claude+isolated",
            MANAGED_CONNECTION_LABEL_KEY: connection.id,
        },
    )
    world.permissions.grant("owner", child.id, LEVEL_OWNER)
    assert (await world.ask("owner", connection.id, child.id) is not None) is allowed
