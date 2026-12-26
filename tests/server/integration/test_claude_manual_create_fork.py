"""New Chat's untouched "Manual" starts Claude Code in Manual, unless the agent names a mode."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from omnigent.native.permission_modes import PERMISSION_LAUNCH_ARGS
from tests.server.helpers import create_test_agent

_UNTOUCHED = {"automatic_approval": False, "terminal_launch_args": None}
_MANUAL = PERMISSION_LAUNCH_ARGS["claude-native"]["default"]


@pytest.mark.parametrize(
    ("own_mode", "extra", "expected"),
    [
        pytest.param(None, _UNTOUCHED, _MANUAL, id="no-mode-untouched"),
        pytest.param(
            "acceptEdits",
            _UNTOUCHED,
            ["--permission-mode", "acceptEdits"],
            id="own-mode-untouched",
        ),
        pytest.param("plan", _UNTOUCHED, ["--permission-mode", "plan"], id="own-plan-untouched"),
        pytest.param(
            "plan", {"terminal_launch_args": _MANUAL}, _MANUAL, id="own-mode-picked-manual"
        ),
        pytest.param(None, {}, None, id="no-mode-api-create"),
        pytest.param(None, {"automatic_approval": False}, None, id="no-mode-plain-opt-out"),
    ],
)
async def test_untouched_manual_yields_to_the_agent_file(
    client: httpx.AsyncClient,
    own_mode: str | None,
    extra: dict[str, Any],  # type: ignore[explicit-any]
    expected: list[str] | None,
) -> None:
    config = {"harness": "claude-native"}
    if own_mode is not None:
        config["permission_mode"] = own_mode
    agent = await create_test_agent(client, executor={"type": "omnigent", "config": config})

    created = await client.post("/v1/sessions", json={"agent_id": agent["id"], **extra})

    assert created.status_code == 201, created.text
    assert created.json()["terminal_launch_args"] == expected
