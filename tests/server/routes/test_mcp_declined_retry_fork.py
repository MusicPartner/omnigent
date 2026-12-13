"""A retry of an MCP tools/call after the user declined its policy question reads as denied."""

from __future__ import annotations

import json

import pytest

from omnigent._fork.declined_elicitations import declined_mcp_elicitations
from omnigent.entities.conversation import Conversation
from omnigent.server.routes import sessions as sessions_mod
from omnigent.server.routes._sessions.helpers import _apply_pending_policy_ask_writes
from omnigent.server.routes.sessions import (
    _handle_mcp_tools_call,
    _pending_policy_ask_writes,
    _PendingPolicyAskWrites,
)

_SESSION_ID = "b7e4a955272645eca39ed2d1064af4c9"
_ELICITATION_ID = "elicit_declined_fork"
_ARGUMENTS = {"command": "id -un"}


class _ConversationStore:
    def __init__(self, conv: Conversation) -> None:
        self._conv = conv

    def get_conversation(self, session_id: str) -> Conversation | None:
        return self._conv if session_id == self._conv.id else None


def _conversation(session_id: str) -> Conversation:
    return Conversation(
        id=session_id,
        created_at=0,
        updated_at=0,
        root_conversation_id=session_id,
        agent_id="ag_test",
    )


async def _decline(session_id: str) -> None:
    _pending_policy_ask_writes[_ELICITATION_ID] = _PendingPolicyAskWrites(
        state_updates=None,
        set_labels=None,
        from_mcp=True,
        reviewed_arguments=_ARGUMENTS,
        mcp_call_identity=(session_id, "sys_os_shell", None, None),
    )
    await _apply_pending_policy_ask_writes(
        session_id,
        _conversation(session_id),
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        {"elicitation_id": _ELICITATION_ID, "action": "decline"},
    )


async def _retry_message(session_id: str, action: str) -> str:
    response = await _handle_mcp_tools_call(
        rpc_id=1,
        session_id=session_id,
        params={
            "name": "sys_os_shell",
            "arguments": _ARGUMENTS,
            "requestState": json.dumps(
                {"session_id": session_id, "elicitation_id": _ELICITATION_ID}
            ),
            "inputResponses": {_ELICITATION_ID: {"action": action}},
        },
        conversation_store=_ConversationStore(_conversation(session_id)),  # type: ignore[arg-type]
        agent_store=None,  # type: ignore[arg-type]
        runner_router=None,
    )
    return json.loads(bytes(response.body))["error"]["message"]


@pytest.fixture(autouse=True)
def _stub_spec_and_clean_state(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sessions_mod, "_load_agent_spec_for_session", lambda conv, store: "spec")
    yield
    _pending_policy_ask_writes.pop(_ELICITATION_ID, None)
    declined_mcp_elicitations.pop(_ELICITATION_ID, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_action", ["decline", "accept"])
async def test_retry_after_decline_is_denied_never_allowed(retry_action: str) -> None:
    """Even a retry claiming ``accept`` stays denied once the user declined."""
    await _decline(_SESSION_ID)

    assert await _retry_message(_SESSION_ID, retry_action) == "Tool call denied by user"


@pytest.mark.asyncio
async def test_decline_in_another_session_does_not_leak_into_this_one() -> None:
    """The remembered decline is bound to its own session; others see the plain not-found error."""
    await _decline("c1c1a955272645eca39ed2d1064af4c9")

    message = await _retry_message(_SESSION_ID, "decline")

    assert message == "Elicitation not found or already resolved"
