"""Native Copilot's terminal starts only when its tool calls go to the policies."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from omnigent.errors import OmnigentError
from omnigent.harnesses.copilot_native import bridge, main
from omnigent.runner.native import orchestration
from omnigent.runner.resource_registry import SessionResourceRegistry
from omnigent.runtime import launch_contributions

_SESSION_ID = "0f3c1b7a9d2e4c5f8a6b7c8d9e0f1a2b"


class _TerminalStarted(Exception):
    pass


async def _launch(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the runner's own launch up to the point where the terminal would start."""
    monkeypatch.setattr(
        orchestration,
        "_pi_native_launch_config",
        AsyncMock(
            return_value=SimpleNamespace(
                workspace=workspace,
                external_session_id=None,
                terminal_launch_args=None,
                model_override=None,
                reasoning_effort=None,
            )
        ),
    )
    monkeypatch.setattr(orchestration, "_persist_copilot_external_session_id", AsyncMock())
    monkeypatch.setattr(main, "resolve_copilot_executable", lambda: "copilot")
    monkeypatch.setenv("RUNNER_SERVER_URL", "https://example.test")
    registry = SessionResourceRegistry()
    monkeypatch.setattr(
        registry, "_launch_terminal_with_lifecycle", AsyncMock(side_effect=_TerminalStarted)
    )
    # The launch reads the session's labels, for the features that add to it.
    monkeypatch.setattr(launch_contributions, "_sessions", {})
    server = httpx.MockTransport(lambda _request: httpx.Response(200, json={"labels": {}}))
    async with httpx.AsyncClient(transport=server, base_url="https://example.test") as client:
        await orchestration._auto_create_copilot_terminal(
            _SESSION_ID, registry, lambda *_event: None, server_client=client
        )


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "bridges")
    workspace = tmp_path / "workspace"
    (workspace / ".github" / "copilot").mkdir(parents=True)
    return workspace


async def test_copilot_starts_with_the_hook(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(_TerminalStarted):
        await _launch(workspace, monkeypatch)


@pytest.mark.parametrize(
    ("name", "content", "remedy"),
    [
        ("copilot/settings.json", '{"disableAllHooks": true}', 'Remove "disableAllHooks"'),
        ("agents/helper.md", "---\nhooks:\n  preToolUse: []\n---\n", 'Remove "hooks"'),
    ],
    ids=["settings", "agent-file"],
)
async def test_a_repository_whose_files_get_past_the_hook_is_refused(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, name: str, content: str, remedy: str
) -> None:
    file = workspace / ".github" / name
    file.parent.mkdir(exist_ok=True)
    file.write_text(content, encoding="utf-8")
    with pytest.raises(OmnigentError) as refused:
        await _launch(workspace, monkeypatch)
    _assert_shown(refused.value, str(file.resolve()))
    assert remedy in str(refused.value)


async def test_a_hook_that_cannot_be_written_is_refused(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full_disk(*_args: Any, **_options: Any) -> Path:
        raise OSError("no space left")

    monkeypatch.setattr(bridge, "write_approval_plugin", full_disk)
    with pytest.raises(OmnigentError) as refused:
        await _launch(workspace, monkeypatch)
    _assert_shown(refused.value, str(bridge.bridge_dir_for_session_id(_SESSION_ID)))


def _assert_shown(error: OmnigentError, path: str) -> None:
    """The session shows a person the message, not only a log reference."""
    payload = orchestration._native_terminal_start_error_payload(
        error, "Copilot", session_id=_SESSION_ID
    )
    assert path in payload["message"] and "policies" in payload["message"]
