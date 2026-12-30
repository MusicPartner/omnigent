"""Fork-owned tests: what an agent writes for a session never acts there past the policies."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from omnigent._fork import patches, subagent_shell_text
from omnigent._fork.copilot_modes import MODE_COMMANDS
from omnigent._fork.subagent_shell_text import as_text, for_terminal
from omnigent.entities import ScheduledTask
from omnigent.harnesses.claude_native.bridge import _paste_payload_bytes
from omnigent.runner import create_runner_app, subagent_work
from omnigent.runner.app import ResolvedSpec
from omnigent.runner.tool_dispatch import execute_tool
from omnigent.server.host_registry import HostRegistry
from omnigent.server.routes.skills import create_skills_router
from omnigent.server.scheduled.fire import _prompt_event
from omnigent.server.scheduled.source_session import run_prompt_text
from omnigent.spec.types import AgentSpec, ExecutorSpec, SkillSpec
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.host_store import HostStore

_PREFIX = "[Message from an agent]\n"
_TRIGGER = "<!-- omnigent-trigger v1 {} -->\n"
_CHILD = "c" * 32
_TASK = "a" * 32


@pytest.mark.parametrize(
    "text", ["!whoami", " \n! whoami", "!!x", "\x01!x", "\x1b \x00!x", "\ufeff!x"]
)
def test_a_leading_shell_escape_gets_a_line_in_front(text: str) -> None:
    assert as_text(text) == _PREFIX + text
    assert _paste_payload_bytes(as_text(text)).startswith(b"[Message")


@pytest.mark.parametrize(
    "text",
    [
        *MODE_COMMANDS,
        "/allow-all on",
        "/add-dir C:/",
        "/mcp add x -- x.exe",
        "/plugin install x@y",
        "/config permissions.defaultMode=bypassPermissions",
        "/after 1s /allow-all",
        "/tools trust-all",
        " \n/YOLO",
        # Terminals drop these characters, ignore separators and complete a lone short name.
        "\ufeff/permissions",
        "/per\x01mis\x1csions show",
        "/adddir C:/",
        "/allow",
        "\uff0fpermissions",
    ],
)
def test_a_command_that_changes_what_a_session_may_do_gets_a_line_in_front(text: str) -> None:
    assert as_text(text) == _PREFIX + text


@pytest.mark.parametrize(
    "text",
    [
        *("review this", "/review", "say hi!", "\x01", "", "/"),
        *("/compact", "/clear", "/goal ship it", "/init", "/plan"),
        *("/my-skill /permissions", "/configure-ci now", "/mcp__docs__search x", "/add a test"),
        *("/usr/bin/env is missing", "Run /permissions yourself"),
    ],
)
def test_other_text_is_unchanged(text: str) -> None:
    assert as_text(text) == text


_TERMINALS = ("claude-native", "copilot-native")
_SKILLS = {"my-skill", "yo", "resume"}


@pytest.mark.parametrize("harness", [*_TERMINALS, None])
@pytest.mark.parametrize(
    "text",
    [
        # GitHub Copilot takes each of these as the nearest command, Claude Code some of them.
        *("/y", "/yo", "/al", "/yloo", "/tmp", "/compct", "/logou", "/perm"),
        *("/resume", "/experimental", "/collect-debug-logs", "/skills", "/resume x"),
        *("/yolo", "/unknown", "/unknown with words", "/y/", "/yolo,", " \n/y"),
        *("/Compact", "/compact\u200b", "\ufeff/compact", "\uff0fcompact", "!whoami"),
        *("/My-Skill", "/my-skil"),
    ],
)
def test_a_terminal_gets_only_exact_harmless_commands_and_skills(
    harness: str | None, text: str
) -> None:
    assert for_terminal(text, harness, _SKILLS) == _PREFIX + text


@pytest.mark.parametrize("harness", [*_TERMINALS, None])
@pytest.mark.parametrize(
    "text",
    [
        *("/compact", "/compact keep the plan", "/context", "/init", "/review"),
        *(
            "/my-skill now",
            "/usr/bin/env is missing",
            "review this",
            "Run /yolo yourself",
            "/",
            "",
        ),
    ],
)
def test_a_terminal_gets_the_rest_unchanged(harness: str | None, text: str) -> None:
    assert for_terminal(text, harness, _SKILLS) == text


@pytest.mark.parametrize(
    "harness,expected",
    [
        ("claude-native", "/clear"),
        ("copilot-native", _PREFIX + "/clear"),
        (None, _PREFIX + "/clear"),
    ],
)
def test_clear_is_text_where_a_sub_agent_would_be_lost(harness: str | None, expected: str) -> None:
    assert for_terminal("/clear", harness, _SKILLS) == expected


@pytest.mark.parametrize("harness", [*_TERMINALS, None])
def test_a_command_that_reaches_past_its_session_is_text(harness: str | None) -> None:
    """A model or an effort becomes the person's default; a skill can have any of the names."""
    names = {"model", "effort", "session", "rewind"}
    for text in ("/model", "/model x", "/effort high", "/session delete x", "/rewind"):
        assert for_terminal(text, harness, names) == _PREFIX + text


@pytest.mark.parametrize("skills", [set(), {"goal"}])
@pytest.mark.parametrize(
    "harness", ["copilot-native", "copilot", "acp", "acp:copilot-cli", "acp:example", None]
)
def test_an_agent_cannot_start_autopilot_with_a_goal(
    harness: str | None, skills: set[str]
) -> None:
    """An ACP session can name no agent, so each one is taken for Copilot."""
    for text in ("/goal ship it", "/goal", " \n/GOAL x", "\ufeff/goal", "\uff0fgoal x"):
        assert for_terminal(text, harness, skills) == _PREFIX + text


@pytest.mark.parametrize("harness", ["claude-native", "claude-sdk", "codex", "codex-native"])
def test_goal_of_another_program_is_unchanged(harness: str) -> None:
    assert for_terminal("/goal ship it", harness, set()) == "/goal ship it"


def test_a_lone_skill_name_cannot_be_corrected_by_copilot() -> None:
    """Copilot may not have loaded the skill yet, and corrects only a lone word."""
    assert for_terminal("/my-skill", "claude-native", _SKILLS) == "/my-skill"
    for harness in ("copilot-native", None):
        assert for_terminal("/my-skill\n", harness, _SKILLS) == "/my-skill (no arguments)"


@pytest.mark.parametrize("harness", ["codex-native", "claude-sdk", "acp:copilot-cli"])
def test_a_harness_that_corrects_nothing_gets_other_commands_unchanged(harness: str) -> None:
    for text in ("/unknown", "/y", "/plan", "/my-skill"):
        assert for_terminal(text, harness, set()) == text
    assert for_terminal("/yolo", harness, set()) == _PREFIX + "/yolo"


async def _called(
    tool_name: str,
    arguments: dict[str, object],
    path: str,
    *,
    harness: str | None = None,
    skills: tuple[str, ...] | None = None,
    caller: str = "parent",
) -> tuple[dict[str, object], str]:
    """What *tool_name* posts to the server path ending in *path*, and what its agent gets back.

    As the real server does, this one lists the skills of ``parent`` and has no list for the
    sub-agent ``_CHILD``, whose skills only the runner finds.

    :param harness: The harness of the sessions, or ``None`` when the server names none.
    :param skills: The skills of the sessions, or ``None`` when nobody can list them.
    :param caller: The session that calls the tool.
    """
    patches.install()
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method in ("POST", "PATCH") and request.url.path.endswith(path):
            bodies.append(json.loads(request.content))
            return httpx.Response(202, json={"queued": True, "id": _CHILD})
        if request.url.path == "/v1/skills":
            if request.url.params["session_id"] != "parent" or skills is None:
                return httpx.Response(409, json={"detail": "session host is not ready"})
            listed = [{"name": name, "description": ""} for name in skills]
            return httpx.Response(200, json={"skills": listed, "warnings": []})
        body = {"id": _CHILD, "agent_id": "worker", "parent_session_id": caller, "title": "t"}
        body |= {"harness": harness} if harness else {}
        return httpx.Response(201 if request.method == "POST" else 200, json=body)

    async def runner_skills(session_id: str) -> list[SkillSpec]:
        assert session_id == _CHILD
        if skills is None:
            raise RuntimeError("the agent of the session could not be read")
        return [SkillSpec(name=name, description="", content="") for name in skills]

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://server") as client:
        subagent_shell_text._RUNNER_SKILLS[client] = runner_skills
        result = await _execute(client, tool_name, arguments, caller, _CHILD)
    assert len(bodies) == 1, result
    return bodies[0], result


async def _execute(
    client: httpx.AsyncClient,
    tool_name: str,
    arguments: dict[str, object],
    caller: str,
    child: str,
) -> str:
    try:
        return await execute_tool(
            tool_name=tool_name,
            arguments=json.dumps(arguments),
            server_client=client,
            conversation_id=caller,
            session_inbox=asyncio.Queue(),
        )
    finally:
        subagent_work.unregister_child_session(child)
        subagent_work.unregister_subagent_work(child)
        subagent_work._session_inboxes_ref.pop(caller, None)


async def _sent(
    tool_name: str,
    arguments: dict[str, object],
    path: str,
    *,
    harness: str | None = None,
    skills: tuple[str, ...] | None = None,
    caller: str = "parent",
) -> dict[str, object]:
    called = await _called(
        tool_name, arguments, path, harness=harness, skills=skills, caller=caller
    )
    return called[0]


@pytest.mark.parametrize("text", ["\x01!whoami", "/allow-all"])
@pytest.mark.parametrize(
    ("tool_name", "arguments", "key"),
    [
        ("sys_session_create", {"agent_id": "worker", "title": "t"}, "message"),
        ("sys_session_send", {"session_id": _CHILD}, "args"),
    ],
)
async def test_a_message_to_a_child_is_text(
    tool_name: str, arguments: dict[str, object], key: str, text: str
) -> None:
    body = await _sent(tool_name, {**arguments, key: text}, "/events")
    data = body["data"]
    assert isinstance(data, dict)
    assert data["content"] == [{"type": "input_text", "text": _PREFIX + text}]


@pytest.mark.parametrize(
    ("harness", "skills", "text", "sent"),
    [
        ("copilot-native", (), "/yloo", _PREFIX + "/yloo"),
        ("copilot-native", (), "/compact", "/compact"),
        ("copilot-native", ("triage",), "/triage", "/triage (no arguments)"),
        ("copilot-native", ("triage",), "/triage 7", "/triage 7"),
        ("copilot-native", None, "/triage 7", _PREFIX + "/triage 7"),
        ("claude-native", ("triage",), "/triage", "/triage"),
        ("claude-native", ("triage",), "/al", _PREFIX + "/al"),
        ("codex-native", None, "/triage", "/triage"),
        (None, None, "/triage", _PREFIX + "/triage"),
        ("copilot", None, "/goal ship it", _PREFIX + "/goal ship it"),
        ("acp", None, "/goal ship it", _PREFIX + "/goal ship it"),
    ],
)
async def test_the_childs_harness_and_skills_decide(
    harness: str | None, skills: tuple[str, ...] | None, text: str, sent: str
) -> None:
    arguments = {"session_id": _CHILD, "args": text}
    body = await _sent("sys_session_send", arguments, "/events", harness=harness, skills=skills)
    data = body["data"]
    assert isinstance(data, dict)
    assert data["content"] == [{"type": "input_text", "text": sent}]


@pytest.mark.parametrize(
    ("folder", "harness", "text", "sent"),
    [
        *(
            (folder, "copilot-native", "/triage issue 7", "/triage issue 7")
            for folder in (
                "repo/.github/skills",
                "home/.copilot/skills",
                "repo/.claude/skills",
                "repo/.agents/skills",
            )
        ),
        ("repo/.claude/skills", "claude-native", "/triage issue 7", "/triage issue 7"),
        ("repo/.claude/skills", "claude-native", "/triage", "/triage"),
        # Claude Code does not read the folder of GitHub Copilot.
        ("repo/.github/skills", "claude-native", "/triage 7", _PREFIX + "/triage 7"),
        ("repo/.github/skills", "copilot-native", "/other 7", _PREFIX + "/other 7"),
        ("repo/.github/skills", "copilot-native", "/yloo", _PREFIX + "/yloo"),
    ],
)
async def test_the_runner_finds_the_skills_of_a_sub_agent(
    folder: str,
    harness: str,
    text: str,
    sent: str,
    tmp_path: Path,
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the server's own route, which has no list for a session without a host."""
    patches.install()
    for name in ("CLAUDE_CONFIG_DIR", "COPILOT_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    skill = tmp_path / folder / "triage"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: triage\ndescription: d\n---\nbody\n")

    conversations = SqlAlchemyConversationStore(db_uri)
    parent = conversations.create_conversation()
    child = conversations.create_conversation(parent_conversation_id=parent.id)
    server = FastAPI()
    server.include_router(
        create_skills_router(HostRegistry(), HostStore(db_uri), conversations), prefix="/v1"
    )
    skill_answers: list[httpx.Response] = []
    messages: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/skills":
            skill_answers.append(
                await httpx.ASGITransport(app=server).handle_async_request(request)
            )
            return skill_answers[-1]
        if request.url.path.endswith("/events"):
            messages.append(json.loads(request.content)["data"]["content"][0]["text"])
            return httpx.Response(202, json={"queued": True})
        if request.url.path == "/v1/info":
            return httpx.Response(200, json={"features": {}})
        body = {"id": child.id, "agent_id": "worker", "harness": harness, "title": "t"}
        return httpx.Response(200, json={**body, "parent_session_id": parent.id})

    async def resolve_spec(_agent_id: str, _session_id: str | None) -> ResolvedSpec:
        spec = AgentSpec(
            spec_version=1, name="worker", executor=ExecutorSpec(config={"harness": harness})
        )
        return ResolvedSpec(spec=spec, workdir=tmp_path / "bundle")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://server") as client:
        create_runner_app(
            spec_resolver=resolve_spec, server_client=client, runner_workspace=tmp_path / "repo"
        )
        arguments: dict[str, object] = {"session_id": child.id, "args": text}
        result = await _execute(client, "sys_session_send", arguments, parent.id, child.id)
    assert [answer.status_code for answer in skill_answers] == [409]
    assert messages == [sent], result
    assert ("note" in json.loads(result)) == (sent != text)


@pytest.mark.parametrize(
    ("harness", "skills", "text", "why"),
    [
        ("copilot-native", None, "/triage 7", "no list of them could be read"),
        ("claude-native", (), "/triage 7", "no skills were found"),
        ("copilot-native", ("triage",), "/triag 7", "it is not a skill there"),
        ("codex-native", None, "/yolo", "not a command that an agent may use"),
        ("copilot-native", ("triage",), "/triage 7", None),
        ("codex-native", None, "/triage 7", None),
        ("copilot-native", None, "Triage issue 7", None),
    ],
)
@pytest.mark.parametrize(
    ("tool_name", "arguments", "key", "path"),
    [
        ("sys_session_create", {"agent_id": "worker", "title": "t"}, "message", "/events"),
        ("sys_session_send", {"session_id": _CHILD}, "args", "/events"),
        (
            "sys_scheduled_task_create",
            {
                "name": "n",
                "rrule": "FREQ=DAILY",
                "agent_id": "worker",
                "project_id": None,
                "permission_mode": None,
                "timezone": "UTC",
            },
            "prompt",
            "/v1/scheduled-tasks",
        ),
    ],
)
async def test_the_agent_is_told_that_its_command_became_text(
    tool_name: str,
    arguments: dict[str, object],
    key: str,
    path: str,
    harness: str,
    skills: tuple[str, ...] | None,
    text: str,
    why: str | None,
) -> None:
    arguments = {**arguments, key: text}
    _, result = await _called(tool_name, arguments, path, harness=harness, skills=skills)
    note = json.loads(result).get("note")
    if why is None:
        assert note is None
    else:
        assert note.startswith(f"`{text.split()[0]}` arrives as plain text and does not run")
        assert why in note


async def test_a_tool_that_failed_says_only_why() -> None:
    patches.install()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/events"):
            return httpx.Response(500, json={"detail": "no"})
        body = {"id": _CHILD, "parent_session_id": "parent", "harness": "claude-native"}
        return httpx.Response(200, json=body)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://server") as client:
        send: dict[str, object] = {"session_id": _CHILD, "args": "/triage 7"}
        sent = await _execute(client, "sys_session_send", send, "parent", _CHILD)
        task: dict[str, object] = {"scheduled_task_id": _TASK, "prompt": "/triage 7"}
        stored = await _execute(client, "sys_scheduled_task_update", task, "parent", _CHILD)
    assert "500" in sent
    assert "error" in json.loads(stored)
    assert "plain text" not in sent + stored


@pytest.mark.parametrize("caller", ["parent", _CHILD])
@pytest.mark.parametrize(
    ("harness", "agent_id", "prompt", "stored"),
    [
        ("copilot-native", "worker", "/yloo", _PREFIX + "/yloo"),
        ("copilot-native", "worker", "/triage", "/triage (no arguments)"),
        ("claude-native", "worker", _TRIGGER + "/triage", _TRIGGER + "/triage"),
        ("codex-native", "worker", "/other", "/other"),
        # Another agent may run in any terminal.
        ("codex-native", "other", "/other", _PREFIX + "/other"),
        ("claude-native", "other", _TRIGGER + "/triage", _TRIGGER + "/triage (no arguments)"),
    ],
)
async def test_a_scheduled_command_follows_the_agent_that_runs_it(
    harness: str, agent_id: str, prompt: str, stored: str, caller: str
) -> None:
    arguments = {
        "name": "n",
        "prompt": prompt,
        "rrule": "FREQ=DAILY",
        "agent_id": agent_id,
        "project_id": None,
        "permission_mode": None,
        "timezone": "UTC",
    }
    body = await _sent(
        "sys_scheduled_task_create",
        arguments,
        "/v1/scheduled-tasks",
        harness=harness,
        skills=("triage",),
        caller=caller,
    )
    assert body["prompt"] == stored


@pytest.mark.parametrize("prompt", ["!whoami", _TRIGGER + "/add-dir /", "/unknown"])
@pytest.mark.parametrize(
    ("changed", "kept"),
    [
        ({"name": "new"}, True),
        ({"agent_id": "worker"}, True),
        ({"agent_id": "other"}, False),
        ({"prompt": "!rm x"}, False),
    ],
)
async def test_a_renamed_task_keeps_the_prompt_of_its_person(
    prompt: str, changed: dict[str, str], kept: bool
) -> None:
    patches.install()
    task = {"id": _TASK, "prompt": prompt, "agent_id": "worker"}
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PATCH":
            bodies.append(json.loads(request.content))
        return httpx.Response(200, json=task if _TASK in request.url.path else {})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://server") as client:
        sent = {"scheduled_task_id": _TASK, "prompt": prompt, "permission_mode": None, **changed}
        result = await _execute(client, "sys_scheduled_task_update", sent, "parent", _CHILD)
    assert len(bodies) == 1, result
    assert bodies[0]["prompt"] == ("" if kept else _PREFIX) + sent["prompt"]


@pytest.mark.parametrize(
    ("prompt", "stored"),
    [
        ("!whoami", _PREFIX + "!whoami"),
        (_TRIGGER + "/add-dir /", _PREFIX + _TRIGGER + "/add-dir /"),
        (_TRIGGER + "!whoami", _PREFIX + _TRIGGER + "!whoami"),
        (" " + _TRIGGER + "!whoami", _PREFIX + " " + _TRIGGER + "!whoami"),
        (_TRIGGER + "Report", _TRIGGER + "Report"),
        ("Report", "Report"),
    ],
)
@pytest.mark.parametrize(
    ("tool_name", "target", "path"),
    [
        ("sys_scheduled_task_create", {"project_id": None}, "/v1/scheduled-tasks"),
        (
            "sys_scheduled_task_update",
            {"scheduled_task_id": _TASK},
            f"/v1/scheduled-tasks/{_TASK}",
        ),
    ],
)
async def test_a_scheduled_prompt_of_an_agent_is_text(
    tool_name: str, target: dict[str, object], path: str, prompt: str, stored: str
) -> None:
    body = await _sent(
        tool_name,
        {
            **target,
            "name": "n",
            "prompt": prompt,
            "rrule": "FREQ=DAILY",
            "agent_id": "worker",
            "permission_mode": None,
            "timezone": "UTC",
        },
        path,
    )
    assert body["prompt"] == stored

    # A run in a copy of a source session trims the prompt before the server sends it.
    for source_session_id in (None, "source"):
        task = ScheduledTask(
            id=_TASK,
            name="n",
            prompt=stored,
            rrule="FREQ=DAILY",
            user_id=None,
            agent_id="worker",
            timezone="UTC",
            created_at=0,
            source_session_id=source_session_id,
        )
        sent = _prompt_event(run_prompt_text(task)).data["content"][0]["text"]
        assert as_text(sent) == sent
        assert ("!whoami" in sent) == ("!whoami" in prompt)
