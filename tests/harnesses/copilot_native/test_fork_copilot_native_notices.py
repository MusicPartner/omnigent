"""A Copilot terminal is told who wrote, that its host restarted, and a changed project text."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from omnigent._fork import copilot_native_status
from omnigent._fork.copilot_native_approvals import hooks_of
from omnigent._fork.copilot_native_notices import PromptNotes
from omnigent._fork.copilot_native_state import PLAIN_TEXT_MARK
from omnigent.harnesses.cursor_native.bridge import wrap_fork_preamble
from omnigent.inner.native_attachments import framework_notices, framework_text_notice_block
from omnigent.runner import session_instructions
from omnigent.runtime.host_restart import HOST_RESTARTED_NOTICE, HostRestartNotices
from omnigent.runtime.prompt import sender_notice
from omnigent.server.project_text_refresh import PUSH_HARNESSES
from tests.harnesses.copilot_native.test_copilot_native_approvals import (  # noqa: F401
    _SESSION,
    _hook,
    bridge_dir,
    plugin,
    relay,
    relays,
    server,
)

ACP = "acp"
TERMINAL = "copilot-native"
ADA = sender_notice("ada@example.com")
BOB = sender_notice("bob@example.com")


@pytest.fixture(autouse=True)
def _forget() -> Iterator[None]:
    yield
    session_instructions.forget_session_instructions(_SESSION)


def _prompt(text: str, **fields: Any) -> dict[str, Any]:
    return {"sessionId": "copilot-1", "cwd": "/repo", "prompt": text, **fields}


@pytest.mark.parametrize(
    ("message", "prompt", "told"),
    [
        ("ship it", "ship it", True),
        # The terminal wraps lines, and a mark keeps Copilot from reading "!" as a command.
        ("!important:\nship  it", f"{PLAIN_TEXT_MARK}!important: ship it", True),
        ("ship it", "[Attached: /files/a.png]\n\nship it", True),
        ("", "[Attachment a.png could not be loaded]", True),
        ("ship it", '[The picture "a.png" is damaged, so it is left out]\n\nship it', True),
        ("ship it", wrap_fork_preamble("You: hello", "ship it"), True),
        # Typed in the terminal while the web message is on its way.
        ("ship it", "do not ship it", False),
        ("ship it", "ship it now", False),
        ("", "ship it", False),
    ],
)
def test_only_the_prompt_with_the_message_gets_its_notes(
    message: str, prompt: str, told: bool
) -> None:
    notes = PromptNotes(_SESSION)
    notes.keep(message, [ADA, "the host restarted"])
    assert notes.take(prompt) == (f"{ADA}\n\nthe host restarted" if told else "")
    # Once, or still there for the prompt that it belongs to.
    assert notes.take(message or "[Attached: /files/a.png]") == (
        "" if told else f"{ADA}\n\nthe host restarted"
    )


def test_a_message_that_never_arrived_leaves_no_notes_for_a_later_equal_one() -> None:
    notes = PromptNotes(_SESSION)
    for text, note in (("ok", "from Ada"), ("next", "from Bob")):
        notes.keep(text, [note])
    assert notes.take("next") == "from Bob"
    assert notes.take("ok") == ""


async def _restarted(folder: Path, harness: str) -> HostRestartNotices:
    before = HostRestartNotices(folder, host_id="host", boot_id="before")
    await before.initialized(_SESSION, harness=harness, has_prior_turns=False)
    notices = HostRestartNotices(folder, host_id="host", boot_id="now")
    await notices.initialized(_SESSION, harness=harness, has_prior_turns=True)
    return notices


def _body(text: str, *notes: str) -> dict[str, Any]:
    blocks = [{"type": "input_text", "text": text}, *map(framework_text_notice_block, notes)]
    return {"content": [{"type": "message", "role": "user", "content": blocks}]}


_FAILED = {"type": "response.failed", "response": {"status": "failed"}}
_CANCELLED = {"type": "response.cancelled", "response": {"status": "cancelled"}}
_COMPLETED = {"type": "response.completed", "response": {"status": "completed"}}


async def _send(notices: HostRestartNotices, body: dict[str, Any], end: Any) -> None:
    """Send *body* as the runner does, whose turn ends with the event *end*."""
    _, carried = await notices.apply(_SESSION, TERMINAL, body)
    if carried is not None and end is not None:
        await notices.observe(_SESSION, TERMINAL, end, carried_notice=carried)


@pytest.mark.parametrize(
    ("end", "then", "told"),
    [
        # Copilot has it, in its queue: the prompt comes later.
        (_COMPLETED, None, True),
        (_FAILED, None, False),
        (_CANCELLED, None, False),
        # The turn broke off without an event, and the next message is not Bob's.
        (None, "send", False),
        # Bob's message was in the queue, which a Stop and a new Copilot empty.
        (_COMPLETED, "stop", False),
        (_COMPLETED, "launch", False),
        # Bob's message still waits there when the next one is sent.
        (_COMPLETED, "send", True),
    ],
)
async def test_a_yes_gets_the_name_of_an_earlier_one_only_if_that_one_arrived(
    tmp_path: Path,
    bridge_dir: Path,  # noqa: F811
    plugin: dict[str, dict[str, Any]],  # noqa: F811
    end: dict[str, Any] | None,
    then: str | None,
    told: bool,
) -> None:
    hooks = hooks_of(bridge_dir)
    assert hooks is not None
    notices = HostRestartNotices(tmp_path / "marks", host_id="host", boot_id="now")
    await _send(notices, _body("yes", BOB), end)
    if then == "send":
        await _send(notices, _body("yes"), _COMPLETED)
    elif then == "stop":
        (bridge_dir / "stop").write_text("pressed", encoding="utf-8")
    elif then == "launch":
        hooks.launched(tmp_path, None)
    answer = {"additionalContext": BOB} if told else {}
    assert _hook(plugin, "userPromptSubmitted", _prompt("yes")) == answer
    assert _hook(plugin, "userPromptSubmitted", _prompt("yes")) == {}


async def test_the_prompt_hook_hands_over_the_sender_and_the_restart(
    tmp_path: Path,
    bridge_dir: Path,  # noqa: F811
    plugin: dict[str, dict[str, Any]],  # noqa: F811
) -> None:
    assert hooks_of(bridge_dir) is not None
    notices = await _restarted(tmp_path / "marks", TERMINAL)

    command = _body("/compact")
    assert await notices.apply(_SESSION, TERMINAL, command) == (command, None)
    _, carried = await notices.apply(_SESSION, TERMINAL, _body("ship it", ADA))
    assert carried == "restarted"

    # A sub-agent's prompt is no message of a person.
    assert _hook(plugin, "userPromptSubmitted", _prompt("ship it", agentId="a1")) == {}
    told = {"additionalContext": f"{ADA}\n\n{HOST_RESTARTED_NOTICE}"}
    assert _hook(plugin, "userPromptSubmitted", _prompt("ship it")) == told
    assert _hook(plugin, "userPromptSubmitted", _prompt("ship it")) == {}

    done = {"type": "response.completed", "response": {"status": "completed"}}
    await notices.observe(_SESSION, TERMINAL, done, carried_notice=carried)
    assert notices.instructions(_SESSION) == ()


@pytest.mark.usefixtures("bridge_dir")
async def test_nobody_is_named_for_a_message_sent_during_a_turn(
    tmp_path: Path,
    bridge_dir: Path,  # noqa: F811
    plugin: dict[str, dict[str, Any]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert hooks_of(bridge_dir) is not None
    events = tmp_path / "events.jsonl"
    session = copilot_native_status._Session(log=(events, bridge_dir))
    monkeypatch.setitem(copilot_native_status._sessions, _SESSION, session)
    monkeypatch.setitem(copilot_native_status._open_turns, events, "copilot:turn")
    notices = HostRestartNotices(tmp_path / "marks", host_id="host", boot_id="now")

    # Bob's "yes" waits in Copilot's queue and is deleted there; the next "yes" is typed.
    await _send(notices, _body("yes", BOB), _COMPLETED)
    assert _hook(plugin, "userPromptSubmitted", _prompt("yes")) == {}


@pytest.mark.usefixtures("bridge_dir")
async def test_without_a_terminal_the_restart_notice_waits(tmp_path: Path) -> None:
    notices = await _restarted(tmp_path / "marks", TERMINAL)
    body = _body("ship it")
    assert await notices.apply(_SESSION, TERMINAL, body) == (body, None)
    assert notices.instructions(_SESSION) == (HOST_RESTARTED_NOTICE,)


async def test_an_acp_agent_gets_the_restart_notice_beside_its_message(tmp_path: Path) -> None:
    notices = await _restarted(tmp_path / "marks", ACP)
    command = _body("/compact")
    assert await notices.apply(_SESSION, ACP, command) == (command, None)
    body, carried = await notices.apply(_SESSION, ACP, _body("ship it"))
    assert carried == "restarted"
    assert framework_notices(body["content"][0]["content"]) == [HOST_RESTARTED_NOTICE]


def test_a_changed_project_text_comes_with_the_next_prompt_once(
    plugin: dict[str, dict[str, Any]],  # noqa: F811
) -> None:
    """Also with a prompt that a person typed in the terminal."""
    assert TERMINAL in PUSH_HARNESSES
    session_instructions.remember_session_instructions(_SESSION, "Be brief.")
    # Before a launch nothing is known to be old.
    assert _hook(plugin, "userPromptSubmitted", _prompt("one")) == {}
    session_instructions.remember_given_instructions(_SESSION, "Be brief.")
    assert _hook(plugin, "userPromptSubmitted", _prompt("two")) == {}

    for text, shown in (("Be thorough.", "Be thorough."), ("", "have been removed")):
        session_instructions.remember_session_instructions(_SESSION, text)
        answer = _hook(plugin, "userPromptSubmitted", _prompt("three"))
        assert answer["additionalContext"].endswith(f"{shown}{'' if text else '.'}")
        assert _hook(plugin, "userPromptSubmitted", _prompt("four")) == {}
