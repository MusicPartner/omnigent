"""A Copilot terminal is told who wrote, that its host restarted, and a changed project text."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from omnigent._fork.copilot_native_approvals import hooks_of
from omnigent._fork.copilot_native_notices import PromptNotes
from omnigent._fork.copilot_native_state import PLAIN_TEXT_MARK
from omnigent.harnesses.copilot_native import forwarder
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


@pytest.mark.parametrize(
    ("record", "shown"),
    [
        ({"data": {"message": "No connectors."}}, "GitHub Copilot warns: No connectors."),
        ({"data": {"message": "No connectors."}, "agentId": "helper"}, None),
        ({"data": {"message": " "}}, None),
        ({}, None),
    ],
)
def test_a_warning_in_the_recording_is_a_notice_in_the_chat(
    record: dict[str, Any], shown: str | None
) -> None:
    event = {"type": "session.warning", "id": "w1", **record}
    item = forwarder._event_to_item(event, "copilot")
    if shown is None:
        assert item is None
        return
    assert item is not None and item.item_type == "error"
    assert item.item_data["level"] == "info"
    assert item.item_data["message"] == shown
    # The answer that is being written stays the turn's answer.
    assert forwarder._assistant_text_after_action("the answer", item) == "the answer"
