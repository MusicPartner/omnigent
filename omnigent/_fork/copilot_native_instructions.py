"""A native Copilot session follows its agent's instructions.

Copilot adds every ``*.instructions.md`` in the folders that ``COPILOT_CUSTOM_INSTRUCTIONS_DIRS``
lists to its system message. Each launch writes the text that native Claude, Codex and Pi get
at startup to such a folder inside the session's bridge folder, so neither the workspace nor
the person's Copilot home changes.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from omnigent._fork.copilot_native_launch import HARNESS, prepare_launch, replace_capabilities
from omnigent._platform import IS_WINDOWS
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.harness_capabilities import InstructionDelivery
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)

_DIRS_ENV = "COPILOT_CUSTOM_INSTRUCTIONS_DIRS"
# Copilot only lists a file by path when it applies to some files; this one applies to all.
_FRONT_MATTER = '---\napplyTo: "**"\n---\n\n'


def _instructions_file(session_id: str) -> Path:
    from omnigent.harnesses.copilot_native.bridge import bridge_dir_for_session_id

    return bridge_dir_for_session_id(session_id) / "instructions" / "omnigent.instructions.md"


async def _write_instructions(session_id: str, server_client: Any, agent_spec: Any) -> None:
    """Replace the session's instructions folder with the text of this launch."""
    from omnigent.harnesses.copilot_native.bridge import prepare_bridge_files
    from omnigent.native.windows_bridge_cleanup import remove_with_retries
    from omnigent.runner.native import orchestration
    from omnigent.runner.session_instructions import (
        latest_session_instructions,
        remember_given_instructions,
    )

    path = _instructions_file(session_id)
    # Reading the launch config can write to the bridge folder, so that must exist first.
    prepare_bridge_files(path.parent.parent)
    # Copilot reads every instructions file in the folder, also one another program left there.
    # The CLI of the stopped session can still hold a file for a moment.
    if await remove_with_retries([path.parent], timeout=5):
        raise OmnigentError(
            f"The instructions folder {path.parent} is in use. Close the program that uses it "
            "and start the session again.",
            code=ErrorCode.HARNESS_NOT_CONFIGURED,
        )
    config = await orchestration._pi_native_launch_config(
        harness=HARNESS, session_id=session_id, server_client=server_client
    )
    memory_opted_out = await orchestration._session_memory_opted_out(
        agent_spec, server_client, session_id
    )
    # A change after this reaches the running Copilot with its next prompt.
    remember_given_instructions(session_id, latest_session_instructions(session_id))
    text = await orchestration._native_startup_instructions(
        agent_spec,
        server_client,
        session_id,
        workspace=config.workspace,
        memory_suppressed=memory_opted_out is not False,
    )
    if text:
        path.parent.mkdir()
        path.write_text(f"{_FRONT_MATTER}{text}\n", encoding="utf-8", newline="\n")


def _contribution(request: LaunchRequest) -> LaunchContribution | None:
    """Add the session's folder after the folders the person's own variable lists."""
    if request.harness != HARNESS or not request.session_id:
        return None
    path = _instructions_file(request.session_id)
    if not path.is_file():
        return None
    folder = str(path.parent)
    if "," in folder:
        # Copilot splits the variable at every comma.
        raise RuntimeError(
            f"GitHub Copilot can't read the agent's instructions, because the path {folder} has "
            f"a comma. Set {'OMNIGENT_DATA_DIR' if IS_WINDOWS else 'TMPDIR'} to a folder without "
            "one and restart the Omnigent host."
        )
    own = os.environ.get(_DIRS_ENV)
    return LaunchContribution(env={_DIRS_ENV: f"{own},{folder}" if own else folder})


prepare_launch(_write_instructions)
register_launch_contributor(
    LaunchContributor(
        "copilot-native-instructions",
        60,
        frozenset({LaunchStage.NATIVE_SESSION}),
        _contribution,
    )
)
replace_capabilities(instruction_delivery=InstructionDelivery.AGENT_STARTUP_ADDITIVE)
