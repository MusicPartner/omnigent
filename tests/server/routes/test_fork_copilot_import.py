"""A person's chats with GitHub Copilot can be imported and go on, as those of Claude Code."""

from __future__ import annotations

import asyncio
import functools
import json
import os
import uuid
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent import cli
from omnigent._fork import copilot_import, copilot_native_state
from omnigent._fork.copilot_native_launch import NativeLaunch, current_launch
from omnigent.db.utils import builtin_agent_id
from omnigent.errors import OmnigentError
from omnigent.harnesses.copilot_native import bridge, forwarder
from omnigent.harnesses.cursor_native.bridge import read_fork_preamble
from omnigent.repl import _resume_picker
from omnigent.runner.native import orchestration
from omnigent.runtime.prompt import SUBAGENT_WAKE_NOTICE_INSTRUCTION as _SUB_AGENTS
from omnigent.runtime.prompt import build_instructions
from omnigent.server.routes import imports
from omnigent.session_import import local
from omnigent.session_import.models import (
    SessionImportEmptyError,
    SessionImportNotFoundError,
    import_item_payload,
)
from omnigent.spec.types import AgentSpec
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from tests._helpers.polling import poll_until_async

_CHAT = "5b0f7c1e-3a52-4c55-9a0e-0d6a2f1b7c11"
_OTHER = "0c6d1f52-8f0b-4b7e-8f55-6f2f0d1c9a22"
_OWN_TERMINAL = bridge.copilot_session_id_for_conversation("a" * 32)
_IMPORT = imports._import_conversation_id("copilot", _CHAT)  # type: ignore[arg-type]
_START = {"type": "session.start", "id": "s", "data": {"context": {"cwd": "/work/app"}}}
_CALL = {"toolCallId": "t1", "toolName": "view", "arguments": {"path": "a.txt"}}
_RECORDS = [
    _START,
    {"type": "user.message", "id": "m", "data": {"content": "notes", "source": "memory"}},
    {"type": "user.message", "id": "u1", "data": {"content": "Fix the login"}},
    {"type": "tool.execution_start", "id": "c1", "data": _CALL},
    {"type": "assistant.message", "id": "x", "agentId": "sub", "data": {"content": "aside"}},
    {"type": "assistant.message", "id": "a1", "data": {"content": "Done."}},
]


@pytest.fixture(autouse=True)
def _copilot_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot"))
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "bridge")
    monkeypatch.setenv("OMNIGENT_RUNNER_WORKSPACE", str(tmp_path))


def _record(
    name: str, records: list[dict[str, Any]], *, about: str | None = None, at: int = 0
) -> Path:
    recording = bridge.copilot_events_file(name)
    recording.parent.mkdir(parents=True)
    recording.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    if about is not None:
        (recording.parent / "workspace.yaml").write_text(about, encoding="utf-8")
    os.utime(recording, (at, at))
    return recording


def _load(name: str = _CHAT) -> Any:
    return local.load_local_session("copilot", name)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("about", "folder", "title"),
    [
        (None, "/work/app", "Fix the login"),
        ("cwd: /work/api\nname: Login bug\n", "/work/api", "Login bug"),
        ("cwd: [", "/work/app", "Fix the login"),
    ],
    ids=["recording-only", "with-its-own-title", "half-written"],
)
def test_a_chat_is_read_as_the_terminal_shows_it(
    about: str | None, folder: str, title: str
) -> None:
    _record(_CHAT, _RECORDS, about=about)
    chat = _load()
    assert (chat.workspace, chat.title) == (folder, title)
    assert [(item.type, item.response_id) for item in chat.items] == [
        ("message", "copilot:u1"),
        ("function_call", "copilot:c1"),
        ("message", "copilot:a1"),
    ]


@pytest.mark.parametrize(
    ("name", "error"),
    [
        (_OTHER, SessionImportNotFoundError),
        ("../" + _CHAT, SessionImportNotFoundError),
        (_CHAT.upper(), SessionImportNotFoundError),
        (_CHAT, SessionImportEmptyError),
    ],
    ids=["unknown", "a-path", "another-spelling", "empty"],
)
def test_what_cannot_be_imported_says_why(name: str, error: type[Exception]) -> None:
    _record(_CHAT, [_START])
    with pytest.raises(error, match="GitHub Copilot session"):
        _load(name)


def test_only_the_persons_own_chats_are_listed_newest_first() -> None:
    assert local.list_recent_local_session_ids("copilot", limit=5) == ()  # type: ignore[arg-type]
    _record(_CHAT, _RECORDS, at=1_000)
    _record(_OTHER, _RECORDS, at=2_000)
    _record(_OWN_TERMINAL, _RECORDS, at=3_000)
    _record("not-an-id", _RECORDS, at=4_000)
    (bridge.copilot_home() / "session-state" / "7d1b1a52-8f0b-4b7e-8f55-6f2f0d1c9a33").mkdir()
    listed = local.list_recent_local_session_ids("copilot", limit=5)  # type: ignore[arg-type]
    assert listed == (_OTHER, _CHAT)


def test_a_chat_that_the_person_did_not_open_is_not_offered() -> None:
    """Copilot's own background run, and one that Omnigent opened without a terminal."""
    background = "7d1b1a52-8f0b-4b7e-8f55-6f2f0d1c9a33"
    data = {"detachedFromSpawningParentSessionId": _CHAT}
    _record(background, [{**_START, "data": data}, *_RECORDS[1:]], at=3_000)
    _record(_OTHER, _RECORDS, at=2_000)
    _record(_CHAT, _RECORDS, about="client_name: github/cli\n", at=1_000)
    copilot_import.note_opened(_OTHER)
    copilot_import.note_opened("../" + _OTHER)  # no id, so it names no file
    # From before the marks: over ACP, and with the SDK on a connection.
    _record(str(uuid.uuid4()), _RECORDS, about="client_name: omnigent\n", at=4_000)
    _record(
        str(uuid.uuid4()),
        [{**_START, "data": {"selectedModel": "omnigent/gpt-4.1"}}, *_RECORDS[1:]],
        at=5_000,
    )
    # With the SDK on the person's own sign-in only the instructions tell.
    for text in (build_instructions(AgentSpec(spec_version=1), None, []), _SUB_AGENTS):
        told = {"type": "system.message", "id": "i", "data": {"role": "system", "content": text}}
        _record(str(uuid.uuid4()), [_START, told, *_RECORDS[1:]], at=6_000)

    listed = local.list_recent_local_session_ids("copilot", limit=1)  # type: ignore[arg-type]

    assert listed == (_CHAT,)
    assert [entry.name for entry in copilot_import._opened_folder().iterdir()] == [_OTHER]


def test_an_old_mark_goes_when_its_recording_is_gone() -> None:
    new = "7d1b1a52-8f0b-4b7e-8f55-6f2f0d1c9a33"
    gone = "9e2c2b63-9a1c-4c8f-9a66-7a3a1e2d0b44"
    folder = copilot_import._opened_folder()

    def marks_after_a_new_chat() -> set[str]:
        for old in (_OTHER, gone):
            copilot_import.note_opened(old)
            os.utime(folder / old, (1_000, 1_000))
        copilot_import.note_opened(new)
        return {mark.name for mark in folder.iterdir()}

    # Copilot's folder may be out of reach for now, which proves nothing.
    assert marks_after_a_new_chat() == {_OTHER, gone, new}
    _record(_OTHER, _RECORDS)
    # The new chat has no recording either, but gets one with its first message.
    assert marks_after_a_new_chat() == {_OTHER, new}


@pytest.mark.parametrize(
    ("command", "looks_up", "remembered"),
    [
        ("copilot --acp", False, True),
        ("copilot --acp", True, False),
        ("other --acp", False, False),
    ],
    ids=["chat", "model-look-up", "another-agent"],
)
async def test_a_chat_over_acp_is_remembered_once(
    monkeypatch: pytest.MonkeyPatch, command: str, looks_up: bool, remembered: bool
) -> None:
    from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
    from omnigent.inner.acp_models import _probe_executor_class

    noted: list[str] = []
    monkeypatch.setattr(copilot_import, "note_opened", noted.append)
    executor_class = _probe_executor_class() if looks_up else AcpExecutor
    executor = executor_class(AcpAgentConfig(command=command, omnigent_mcp=False))

    async def rpc(_method: str, _params: object, **_options: object) -> dict[str, Any]:
        return {"result": {"sessionId": _CHAT}}

    monkeypatch.setattr(executor, "_rpc", rpc)
    assert [await executor._ensure_session() for _ in range(2)] == [_CHAT, _CHAT]

    assert noted == ([_CHAT] if remembered else [])


@pytest.mark.parametrize(
    "hidden",
    [{"source": "skill-pdf"}, {"source": "agent-x"}, {"isAutopilotContinuation": True}],
    ids=["skill", "agent", "autopilot"],
)
def test_text_that_copilot_wrote_is_not_the_persons(hidden: dict[str, Any]) -> None:
    text = {"type": "user.message", "id": "h", "data": {"content": "Hidden", **hidden}}
    _record(_CHAT, [_START, text, *_RECORDS[2:]])

    loaded = _load()

    assert "Hidden" not in str(loaded.items)
    assert loaded.title == "Fix the login"
    assert import_item_payload(loaded.items[0])["data"]["content"][0]["text"] == "Fix the login"


def test_the_command_offers_every_source() -> None:
    harness = next(p for p in cli.import_session_command.params if p.name == "harness")
    assert list(harness.type.choices) == [
        "all",
        *("claude", "codex", "copilot", "kimi", "kiro", "opencode", "pi", "qwen"),
    ]


async def test_an_imported_chat_is_a_copilot_terminal_session(
    client: httpx.AsyncClient, db_uri: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = "copilot-native-ui"
    SqlAlchemyAgentStore(db_uri).create(
        builtin_agent_id(agent), name=agent, bundle_location=f"builtin://{agent}"
    )
    _record(_CHAT, _RECORDS)
    chat = _load()
    body = {
        "source": "copilot",
        "external_session_id": _CHAT,
        "workspace": chat.workspace,
        "items": [import_item_payload(item) for item in chat.items],
    }
    created = await client.post("/v1/imports", json=body)
    assert created.status_code == 201, created.text
    session_id = created.json()["session_id"]
    assert session_id == _IMPORT
    assert copilot_import.is_import_of(session_id, _CHAT)

    session = (await client.get(f"/v1/sessions/{session_id}")).json()
    assert session["external_session_id"] == _CHAT
    assert session["labels"]["omnigent.wrapper"] == agent
    assert (await client.post("/v1/imports", json=body)).status_code == 409

    # The person goes on in Copilot, and only then opens the chat here.
    recording = bridge.copilot_events_file(_CHAT)
    later = [
        {"type": "user.message", "id": "u2", "data": {"content": "And the logout"}},
        {"type": "assistant.message", "id": "a2", "data": {"content": "Done too."}},
    ]
    with recording.open("a", encoding="utf-8") as log:
        log.writelines(json.dumps(record) + "\n" for record in later)
    monkeypatch.setattr(
        "omnigent.cli_auth.open_server_client", lambda *_, **__: nullcontext(client)
    )
    mirror = asyncio.create_task(
        forwarder.forward_copilot_events_to_session(
            base_url="http://server.example.com",
            headers={},
            session_id=session_id,
            bridge_dir=tmp_path / "mirror",
            agent_name=agent,
            events_file=recording,
            poll_interval_s=0.01,
        )
    )
    size = recording.stat().st_size
    await poll_until_async(
        lambda: forwarder._read_state(tmp_path / "mirror").offset == size, timeout_s=30.0
    )
    mirror.cancel()
    await asyncio.gather(mirror, return_exceptions=True)

    items = (await client.get(f"/v1/sessions/{session_id}/items")).json()["data"]
    texts = [item["content"][0]["text"] for item in items if item["type"] == "message"]
    assert texts == ["Fix the login", "Done.", "And the logout", "Done too."]


@pytest.mark.parametrize(("statuses", "read"), [([503, 200], {"a1"}), ([503, 503], set())])
async def test_an_import_is_read_back_again_and_else_shows_nothing_twice(
    monkeypatch: pytest.MonkeyPatch, statuses: list[int], read: set[str]
) -> None:
    recording = _record(_CHAT, _RECORDS)
    items = {"data": [{"response_id": "copilot:a1"}]}
    restarts = httpx.MockTransport(lambda _: httpx.Response(statuses.pop(0), json=items))
    monkeypatch.setattr(copilot_native_state, "_READ_AGAIN_S", (0.0,))
    connection = {"base_url": "http://server.example.com", "headers": {}}
    async with httpx.AsyncClient(transport=restarts, base_url=connection["base_url"]) as server:
        monkeypatch.setattr(
            "omnigent.cli_auth.open_server_client", lambda *_, **__: nullcontext(server)
        )
        ids = await copilot_native_state._imported_ids(forwarder, _IMPORT, connection, recording)
    assert ids == read
    posted = copilot_native_state._posted_before(forwarder, recording, ids)
    assert posted.seen_uuids == ["s", "m", "u1", "c1", "a1"]


@pytest.mark.parametrize(
    ("session_id", "names", "refused"),
    [
        (_IMPORT, _CHAT, False),
        (_IMPORT, _OTHER, True),
        ("b" * 32, _CHAT, True),
    ],
    ids=["its-own", "an-import-pointed-elsewhere", "import-labels-on-another-session"],
)
async def test_a_terminal_opens_only_the_conversation_that_was_imported_into_it(
    session_id: str, names: str, refused: bool
) -> None:
    """Whoever may edit a session can write its labels and the conversation it names."""
    session = {
        "labels": {
            "omnigent.import.source": "copilot",
            "omnigent.import.external_session_id": names,
        },
        "external_session_id": names,
    }
    _record(names, _RECORDS)
    says = pytest.raises(OmnigentError, match="not its own") if refused else nullcontext()
    with says:
        config = await _launch(session_id, session)
        assert config.external_session_id == names


async def test_a_chat_that_goes_on_does_not_take_the_recording_of_an_import() -> None:
    """``/resume`` in another chat's terminal can open what was imported."""
    _record(_CHAT, _RECORDS)
    await _launch(_IMPORT, {"labels": {}, "external_session_id": _CHAT})
    assert not copilot_import.release_recording(_CHAT, _LEFT)
    with pytest.raises(OmnigentError, match="not its own"):
        await _launch(_NEXT, _continues(_LEFT))
    # Deleted in Omnigent, it can be imported again and opens it again.
    assert local.list_recent_local_session_ids("copilot", limit=5) == (_CHAT,)  # type: ignore[arg-type]
    await _launch(_IMPORT, {"labels": {}, "external_session_id": _CHAT})


_LEFT, _NEXT = "c" * 32, "d" * 32


def _continues(source: str, names: str = _CHAT) -> dict[str, Any]:
    return {"labels": {"omnigent.fork.source_id": source}, "external_session_id": names}


async def test_only_the_first_chat_that_goes_on_opens_what_a_terminal_left() -> None:
    _record(_CHAT, _RECORDS)
    _record(_OTHER, _RECORDS)
    not_its_own = functools.partial(pytest.raises, OmnigentError, match="not its own")
    with not_its_own():  # no terminal went on to it
        await _launch(_NEXT, _continues(_LEFT))
    assert copilot_import.release_recording(_CHAT, _LEFT)
    with not_its_own():  # it continues another chat, or none
        await _launch("e" * 32, _continues("b" * 32))
    with not_its_own():
        await _launch("e" * 32, {"labels": {}, "external_session_id": _CHAT})
    with not_its_own():
        await _launch(_NEXT, _continues(_LEFT, _OTHER))

    # Also after the runner or the host starts again: nothing of it is only in memory.
    for _ in range(2):
        assert (await _launch(_NEXT, _continues(_LEFT))).external_session_id == _CHAT
    # Two chats made from the same one, and one made from the chat that has it.
    for source in (_LEFT, _NEXT):
        with not_its_own():
            await _launch("e" * 32, _continues(source))
    assert not copilot_import.release_recording(_CHAT, _NEXT)
    assert copilot_import.recorded_id(_NEXT) == _CHAT
    assert local.list_recent_local_session_ids("copilot", limit=5) == (_OTHER,)  # type: ignore[arg-type]


@pytest.mark.parametrize("name", ["../" + _CHAT, _CHAT.upper(), "not-an-id", ""])
def test_only_an_id_of_copilot_can_be_released_or_claimed(name: str, tmp_path: Path) -> None:
    assert not copilot_import.release_recording(name, _LEFT)
    assert not copilot_import.claim_recording(_NEXT, name, _LEFT)
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize(
    ("session_id", "session"),
    [
        (_IMPORT, {"labels": {}, "external_session_id": _CHAT}),
        (_NEXT, _continues(_LEFT)),
    ],
    ids=["imported", "continued"],
)
@pytest.mark.parametrize("on_its_computer", [True, False])
async def test_on_another_computer_the_history_goes_with_the_first_message(
    on_its_computer: bool, session_id: str, session: dict[str, Any]
) -> None:
    if on_its_computer:
        _record(_CHAT, _RECORDS)
        copilot_import.release_recording(_CHAT, _LEFT)
    for _ in range(2):  # also when the terminal starts again before the first message
        assert (await _launch(session_id, session)).external_session_id == _CHAT
    told = read_fork_preamble(bridge.bridge_dir_for_session_id(session_id))
    assert (told is None) is on_its_computer
    assert on_its_computer or "Fix the login" in str(told)


async def test_no_chat_takes_the_id_of_a_terminal_that_did_not_run_here() -> None:
    with pytest.raises(OmnigentError, match="not its own"):
        await _launch(_NEXT, _continues(_LEFT, _OWN_TERMINAL))


async def _launch(session_id: str, session: dict[str, Any]) -> Any:
    message = {
        "id": "i1",
        "type": "message",
        "role": "user",
        "content": [{"type": "input_text", "text": "Fix the login"}],
    }

    def answer(request: httpx.Request) -> httpx.Response:
        items = request.url.path.endswith("/items")
        return httpx.Response(
            200, json={"data": [message], "has_more": False} if items else session
        )

    bridge.bridge_dir_for_session_id(session_id).mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(answer), base_url="http://server.example.com"
    ) as client:
        token = current_launch.set(NativeLaunch(session))
        try:
            return await orchestration._pi_native_launch_config(
                session_id=session_id, server_client=client, harness="copilot-native"
            )
        finally:
            current_launch.reset(token)


def test_the_resume_list_finds_the_recording_of_an_import() -> None:
    _record(_OTHER, _RECORDS)
    row = SimpleNamespace(id=_IMPORT, labels={"omnigent.wrapper": "copilot-native-ui"})
    assert _resume_picker._launch_state_for_row(row) is None
    _record(_CHAT, _RECORDS)
    assert _resume_picker._launch_state_for_row(row).working_directory == "/work/app"
