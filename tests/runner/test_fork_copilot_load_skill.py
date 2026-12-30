"""``load_skill`` in a Copilot session finds the skills that Copilot itself loads there."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnigent._fork import patches
from omnigent.spec.types import AgentSpec, ExecutorSpec


def _spec(harness: str) -> AgentSpec:
    executor = ExecutorSpec(type="omnigent", config={"harness": harness})
    return AgentSpec(spec_version=1, name="t", executor=executor)


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repository with a skill that only Copilot reads, and a home without any."""
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    monkeypatch.delenv("COPILOT_HOME", raising=False)
    repository = tmp_path / "repository"
    skill = repository / ".github" / "skills" / "ship"
    skill.mkdir(parents=True)
    (repository / ".git").mkdir()
    (skill / "SKILL.md").write_text(
        "---\nname: ship\ndescription: Ship it\n---\nPush the tag.\n", encoding="utf-8"
    )
    (skill / "steps.md").write_text("one", encoding="utf-8")
    return repository


@pytest.mark.parametrize(
    ("declared", "session", "found"),
    [
        ("copilot-native", "copilot-native", True),
        ("copilot", "copilot", True),
        ("acp:copilot-cli", "acp:copilot-cli", True),
        # The session runs another harness than its agent file names.
        ("claude-sdk", "copilot", True),
        ("copilot", "claude-sdk", False),
        ("claude-native", None, False),
        ("codex-native", None, False),
    ],
)
async def test_the_call_reads_the_skills_of_the_sessions_harness(
    declared: str, session: str | None, found: bool, workspace: Path
) -> None:
    patches.install()
    from omnigent.runner.tool_dispatch import execute_tool

    async def run(tool: str, arguments: str) -> str:
        return await execute_tool(
            tool_name=tool,
            arguments=arguments,
            agent_spec=_spec(declared),
            runner_workspace=workspace,
            effective_harness=session,
        )

    loaded = await run("load_skill", '{"name": "ship"}')
    assert loaded.startswith("Push the tag.") if found else "'ship' not found" in loaded
    if found:  # one list for both tools
        assert await run("read_skill_file", '{"skill_name": "ship", "path": "steps.md"}') == "one"


async def test_a_skill_for_the_model_alone_is_loaded_and_not_in_the_menu(
    workspace: Path,
) -> None:
    skill = workspace / ".github" / "skills" / "steer"
    skill.mkdir()
    (skill / "SKILL.md").write_text(
        "---\nname: steer\ndescription: Steer\nuser-invocable: false\n---\nHold the line.\n",
        encoding="utf-8",
    )
    patches.install()
    from omnigent.runner.tool_dispatch import execute_tool
    from omnigent.spec.skill_sources import resolve_session_skills

    loaded = await execute_tool(
        tool_name="load_skill",
        arguments='{"name": "steer"}',
        agent_spec=_spec("copilot"),
        runner_workspace=workspace,
        effective_harness="copilot",
    )

    assert loaded.startswith("Hold the line.")
    menu = [each.name for each in resolve_session_skills(_spec("copilot"), (workspace,), None)]
    assert "ship" in menu and "steer" not in menu


@pytest.mark.parametrize(
    ("harness", "named"),
    [("copilot-native", True), ("copilot", True), ("claude-native", False), ("codex", False)],
)
def test_the_tools_description_names_those_skills(
    harness: str, named: bool, workspace: Path
) -> None:
    patches.install()
    from omnigent.tools.manager import ToolManager

    manager = ToolManager(_spec(harness), workdir=workspace, os_env_schema_only=True)
    try:
        schemas = {s["function"]["name"]: s["function"] for s in manager.get_tool_schemas()}
    finally:
        manager.shutdown()
    listed = schemas["load_skill"]["description"].partition("Available skills: ")[2].split(", ")
    assert ("ship" in listed) is named
