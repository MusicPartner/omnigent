"""A native Copilot launch delivers its agent's instructions through a folder of its own."""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from omnigent import harness_plugins
from omnigent.harness_capabilities import InstructionDelivery
from omnigent.harnesses.copilot_native import bridge
from omnigent.runner.native import orchestration
from omnigent.runtime.prompt import WORKSPACE_IMAGE_INSTRUCTION, compose_delivered_instructions
from omnigent.spec.types import AgentSpec
from tests.runner.test_fork_copilot_native_launch import SESSION, start  # noqa: F401

DIRS = "COPILOT_CUSTOM_INSTRUCTIONS_DIRS"
FRONT_MATTER = '---\napplyTo: "**"\n---\n\n'


@pytest.fixture(autouse=True)
def _no_folders_of_the_person(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(DIRS, raising=False)


def _spec(instructions: str | None) -> AgentSpec:
    return AgentSpec(spec_version=1, name="t", instructions=instructions)


def _folder() -> Path:
    return bridge.bridge_dir_for_session_id(SESSION) / "instructions"


def _delivered() -> str:
    (file,) = _folder().iterdir()
    assert file.name == "omnigent.instructions.md"
    return file.read_bytes().decode("utf-8")


async def test_each_launch_delivers_the_agents_current_text_as_utf8(
    start: Callable[..., Any],  # noqa: F811
    latest_instructions: dict[str, str],
) -> None:
    latest_instructions[SESSION] = "Project guidance."
    for authored in ("Svara på svenska. 日本語 ✓", "---\nChanged: yes\n---", None):
        spec = await start(agent_spec=_spec(authored))
        assert spec.env[DIRS] == str(_folder())
        assert DIRS not in spec.env_unset
        expected = [authored, WORKSPACE_IMAGE_INSTRUCTION, "Project guidance."]
        assert _delivered() == FRONT_MATTER + "\n\n".join(filter(None, expected)) + "\n"


async def test_a_launch_without_any_text_leaves_no_file_and_no_variable(
    start: Callable[..., Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await start(agent_spec=_spec("Old text."))
    monkeypatch.setattr(orchestration, "_native_startup_instructions", AsyncMock(return_value=""))
    spec = await start(agent_spec=_spec(None))
    assert DIRS not in spec.env
    assert not _folder().exists()


async def test_a_file_held_for_a_moment_does_not_stop_the_relaunch(
    start: Callable[..., Any],  # noqa: F811
) -> None:
    await start(agent_spec=_spec("Old text."))
    (file,) = _folder().iterdir()
    held = file.open("rb")
    release = threading.Timer(0.5, held.close)
    release.start()
    try:
        await start(agent_spec=_spec("New text."))
    finally:
        release.join()
    assert "New text." in _delivered()


async def test_the_bridge_folder_exists_before_the_launch_config_is_read(
    start: Callable[..., Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    read = orchestration._pi_native_launch_config

    async def read_and_write(**kwargs: Any) -> Any:
        # What a feature does that stores a part of the launch beside the bridge files.
        (_folder().parent / "from-the-launch-config").touch()
        return await read(**kwargs)

    monkeypatch.setattr(orchestration, "_pi_native_launch_config", read_and_write)
    assert DIRS in (await start(agent_spec=_spec("Be brief."))).env


async def test_the_persons_own_folders_stay_first(
    start: Callable[..., Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(DIRS, "~/rules,/srv/team")
    spec = await start(agent_spec=_spec("Be brief."))
    assert spec.env[DIRS] == f"~/rules,/srv/team,{_folder()}"


async def test_only_the_bridge_folder_is_written(
    start: Callable[..., Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    await start(agent_spec=_spec("Be brief."))
    # The workspace is ``tmp_path`` itself and the Copilot home is ``tmp_path / "copilot"``.
    assert [entry.name for entry in tmp_path.iterdir()] == ["bridge"]


async def test_a_comma_in_the_bridge_path_refuses_the_launch(
    start: Callable[..., Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "Last, First")
    with pytest.raises(RuntimeError) as raised:
        await start(agent_spec=_spec("Be brief."))
    message = str(raised.value)
    assert str(tmp_path / "Last, First") in message
    # The setting that moves the folder on this platform.
    setting = "OMNIGENT_DATA_DIR" if sys.platform == "win32" else "TMPDIR"
    assert f"has a comma. Set {setting} to a folder without one" in message


@pytest.mark.parametrize("opted_out", [False, True, None])
async def test_memory_guidance_follows_the_persons_choice(
    opted_out: bool | None,
    start: Callable[..., Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        orchestration, "_session_memory_opted_out", AsyncMock(return_value=opted_out)
    )
    monkeypatch.setattr(
        orchestration, "memory_startup_guidance", AsyncMock(return_value="MEMORY GUIDANCE")
    )
    await start(agent_spec=_spec("Be brief."))
    assert ("MEMORY GUIDANCE" in _delivered()) is (opted_out is False)


def test_the_capability_row_says_the_text_is_delivered_at_startup() -> None:
    declared = harness_plugins.harness_capabilities()["copilot-native"]
    assert declared.instruction_delivery is InstructionDelivery.AGENT_STARTUP_ADDITIVE
    delivered = compose_delivered_instructions(_spec("Be brief."), "copilot-native")
    assert delivered.text == f"Be brief.\n\n{WORKSPACE_IMAGE_INSTRUCTION}"
