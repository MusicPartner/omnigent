"""Native Copilot's calls get one verdict and one question: what the server adds for that."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from omnigent._fork.copilot_native_hooks import call_digest, checked_call
from omnigent._wrapper_labels import COPILOT_NATIVE_WRAPPER_VALUE, WRAPPER_LABEL_KEY
from omnigent.runner.identity import RUNNER_TUNNEL_TOKEN_HEADER, token_bound_runner_id
from omnigent.runner.proxy_mcp_manager import ProxyMcpManager
from omnigent.runtime import get_conversation_store
from tests.server.helpers import create_session_for_agent, create_test_agent
from tests.server.helpers import policy_tool_call_request as tool_call
from tests.server.integration import test_sessions_policy_evaluate as evaluate_tests


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ("accept", {"result": "POLICY_ACTION_ALLOW", "approved": True}),
        (
            "decline",
            {"result": "POLICY_ACTION_DENY", "reason": "admin__ask_bash: Approve running Bash?"},
        ),
    ],
)
async def test_only_an_approved_card_is_marked(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    expected: dict[str, object],
) -> None:
    evaluate_tests._patch_default_policies(monkeypatch, f"{evaluate_tests.__name__}._ask_for_bash")
    agent = await create_test_agent(client)
    session_id = await create_session_for_agent(client, agent["id"])
    await asyncio.to_thread(
        get_conversation_store().set_labels,
        session_id,
        {WRAPPER_LABEL_KEY: COPILOT_NATIVE_WRAPPER_VALUE},
    )
    url = f"/v1/sessions/{session_id}"

    allowed = await client.post(f"{url}/policies/evaluate", json=tool_call("Read"))
    assert allowed.json() == {"result": "POLICY_ACTION_ALLOW"}

    # Started first, so it listens before the call can raise its card.
    drain = asyncio.create_task(evaluate_tests._drain_elicitation_id(session_id))
    asked = asyncio.create_task(client.post(f"{url}/policies/evaluate", json=tool_call("Bash")))
    resolved = await client.post(
        f"{url}/elicitations/{await drain}/resolve", json={"action": action}
    )
    assert resolved.status_code == 202, resolved.text
    assert (await asked).json() == expected


_ARGUMENTS = {"command": "echo hello"}
_TOKEN = "token-of-the-bound-runner"


@pytest.mark.parametrize(
    ("harness", "token", "checked", "is_evaluated"),
    [
        pytest.param(COPILOT_NATIVE_WRAPPER_VALUE, _TOKEN, _ARGUMENTS, False, id="checked"),
        pytest.param(COPILOT_NATIVE_WRAPPER_VALUE, _TOKEN, None, True, id="no-mark"),
        pytest.param(
            COPILOT_NATIVE_WRAPPER_VALUE, _TOKEN, {"command": "ls"}, True, id="another-call"
        ),
        pytest.param(COPILOT_NATIVE_WRAPPER_VALUE, "other", _ARGUMENTS, True, id="other-runner"),
        pytest.param(COPILOT_NATIVE_WRAPPER_VALUE, "", _ARGUMENTS, True, id="no-runner"),
        pytest.param("claude-code-native-ui", _TOKEN, _ARGUMENTS, True, id="other-harness"),
    ],
)
async def test_only_the_call_that_the_hook_checked_is_not_evaluated_again(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    harness: str,
    token: str,
    checked: dict[str, str] | None,
    is_evaluated: bool,
) -> None:
    """The policy denies the tool, so a call that is evaluated here does not get through."""
    evaluate_tests._patch_default_policies(
        monkeypatch, f"{evaluate_tests.__name__}._deny_bash_tool"
    )
    agent = await create_test_agent(client)
    session_id = await create_session_for_agent(client, agent["id"])
    store = get_conversation_store()
    await asyncio.to_thread(store.set_labels, session_id, {WRAPPER_LABEL_KEY: harness})
    await asyncio.to_thread(store.set_runner_id, session_id, token_bound_runner_id(_TOKEN))
    client.headers[RUNNER_TUNNEL_TOKEN_HEADER] = token
    mark = checked_call.set(call_digest("Bash", checked) if checked else None)
    try:
        output = await ProxyMcpManager(session_id=session_id, ap_client=client).call_tool(
            None, "Bash", _ARGUMENTS
        )
    finally:
        checked_call.reset(mark)
    # Without a runner to run it on, a call that got through ends with this error.
    assert ("Bash is blocked by admin policy." in output) is is_evaluated
    assert ("No runner bound" in output) is not is_evaluated
