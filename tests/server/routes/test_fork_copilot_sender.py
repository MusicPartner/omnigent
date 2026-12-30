"""In a shared project Copilot and ACP agents are told who wrote, beside the typed text."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.inner.native_attachments import framework_notices
from omnigent.runtime.prompt import sender_notice
from omnigent.server.routes._sessions.orchestration import _dispatch_session_event_to_runner_impl
from omnigent.server.schemas import SessionEventInput
from tests.server.routes.test_message_sender_context import BOB, sender_session  # noqa: F401


@pytest.mark.parametrize("sender_context", [True, False])
@pytest.mark.parametrize("harness", ["copilot-native", "copilot", "acp:copilot-cli"])
async def test_every_copilot_form_is_told_who_wrote(
    sender_session: Any,  # noqa: F811
    harness: str,
    sender_context: bool,
) -> None:
    _app, store, conv, runner, sent = sender_session
    conv.harness_override = harness
    typed = [{"type": "input_text", "text": "ship it"}]
    await _dispatch_session_event_to_runner_impl(
        conv.id,
        conv,
        SessionEventInput(type="message", data={"role": "user", "content": typed}),
        store,
        runner,
        agent_name=None,
        file_store=None,
        artifact_store=None,
        created_by=BOB,
        native_terminal_ready=True,
        sender_context=sender_context,
        factory=None,
    )
    content = sent[-1]["content"]
    assert content[: len(typed)] == typed
    assert framework_notices(content) == ([sender_notice(BOB)] if sender_context else [])
