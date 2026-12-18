from __future__ import annotations

import pytest

from omnigent.policies.builtins.safety import detect_loop
from tests.policies.builtins.helpers import tool_call_event


@pytest.mark.parametrize(
    ("poll_tool", "poll_args"),
    [
        (None, {}),
        ("read_powershell", {"shellId": "example"}),
        ("read_bash", {"shellId": "example"}),
        ("TaskOutput", {"task_id": "example", "block": False}),
        ("write_stdin", {"session_id": 123, "chars": ""}),
        ("write_stdin", {"session_id": 123}),
    ],
)
def test_polling_does_not_count_toward_retry_loop(
    poll_tool: str | None, poll_args: dict[str, object]
) -> None:
    policy = detect_loop()
    state: dict[str, object] = {}
    for expected in ("ALLOW", "ALLOW", "ASK"):
        if poll_tool is not None:
            for _ in range(10):
                result = policy(tool_call_event(poll_tool, poll_args, state))
                assert result == {"result": "ALLOW"}
        result = policy(
            tool_call_event("write_stdin", {"session_id": 123, "chars": "exit 1\n"}, state)
        )
        assert result["result"] == expected
        for update in result["state_updates"]:
            state[update["key"]] = update["value"]
