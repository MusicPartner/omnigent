"""Zip, Office, database and video files for the GitHub Copilot terminal."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from omnigent.harnesses.copilot_native import bridge
from omnigent.inner import native_attachments
from omnigent.native.native_coding_agents import native_coding_agent_for_harness
from omnigent.runtime.launch_contributions import LaunchRequest, LaunchStage, compose_native
from omnigent.server.routes._sessions.helpers import _require_filesystem_attachment_harness


async def test_a_copilot_terminal_session_takes_and_keeps_filesystem_files() -> None:
    agent = native_coding_agent_for_harness("copilot-native")
    assert agent is not None
    conversation = SimpleNamespace(labels=agent.presentation_labels)

    # Raises 415 for a harness that cannot open the file.
    await _require_filesystem_attachment_harness(conversation, "data.xlsx")

    assert "copilot-native" in native_attachments.FILESYSTEM_ATTACHMENT_HARNESSES


def test_the_launch_allows_the_folder_the_sessions_files_go_to() -> None:
    session = "conv_copilot_files"
    plan = compose_native(
        LaunchRequest(
            LaunchStage.NATIVE_SESSION, "copilot-native", "copilot-native", session, {}, labels={}
        )
    )

    folder = Path(plan.args[plan.args.index("--add-dir") + 1])
    assert folder.is_dir()
    block = {"type": "input_file", "filename": "a.zip", "file_data": "data:x/y;base64,UEs="}
    # The folder made at the launch is one the placement accepts.
    path = native_attachments.materialize_attachment(
        block, bridge.bridge_dir_for_session_id(session)
    )
    assert path is not None and path.parent == folder
