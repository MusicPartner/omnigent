"""Stdio ACP agent with models, one command call per prompt and a permission question.

Run it as a script: ``python fork_acp_agent.py``. The last line of a prompt is the command it
asks to run. An allowed command is only written to ``RAN_FILE`` in the session's folder, never
executed, so ``git push --force`` is a safe thing to send. The reply says whether the command
was allowed and names the agent's model and environment variables (never their values).
Standard library only.
"""

from __future__ import annotations

import itertools
import json
import os
import sys
from pathlib import Path

VERSION = "1.0.0"
MODELS = {"fake-small": "Fake Small", "fake-large": "Fake Large"}
RAN_FILE = "fake-agent-ran.txt"
SESSION_ID = "fork-acp-session"

_OPTIONS = [
    {"optionId": "allow-once", "name": "Allow once", "kind": "allow_once"},
    {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"},
]


def _send(**message: object) -> None:
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)


def _update(session_update: str, **fields: object) -> None:
    update = {"sessionUpdate": session_update, **fields}
    _send(method="session/update", params={"sessionId": SESSION_ID, "update": update})


def _allowed(call: dict[str, object]) -> tuple[bool, str]:
    """Ask the client for permission; only its explicit allow option counts as a yes.

    The second value is the reason the client gave with a no, if any.
    """
    request_id = f"permission-{call['toolCallId']}"
    params = {"sessionId": SESSION_ID, "toolCall": call, "options": _OPTIONS}
    _send(id=request_id, method="session/request_permission", params=params)
    for line in sys.stdin:
        answer = json.loads(line)
        if answer.get("id") == request_id:
            result = answer.get("result", {})
            reason = result.get("_meta", {}).get("ai.omnigent/policyFeedback", "")
            return result.get("outcome", {}).get("optionId") == "allow-once", reason
    return False, ""


def _prompt(call_id: str, blocks: list[dict[str, str]], model: str, folder: Path) -> None:
    text = "\n".join(block["text"] for block in blocks if block["type"] == "text")
    command = text.strip().splitlines()[-1]
    call: dict[str, object] = {
        "toolCallId": call_id,
        "title": command,
        "kind": "execute",
        "rawInput": {"command": command},
    }
    _update("tool_call", status="pending", **call)
    allowed, reason = _allowed(call)
    if allowed:
        with (folder / RAN_FILE).open("a", encoding="utf-8") as ran:
            ran.write(command + "\n")
    _update("tool_call_update", toolCallId=call_id, status="completed" if allowed else "failed")
    reply = (
        f"{'Allowed' if allowed else 'Refused'}: {command}\n"
        + (f"Reason: {reason}\n" if reason else "")
        + f"Model: {model}\n"
        f"Environment: {' '.join(sorted(os.environ))}"
    )
    _update("agent_message_chunk", content={"type": "text", "text": reply})


def main() -> None:
    if "--version" in sys.argv[1:]:
        print(VERSION)
        return
    model = next(iter(MODELS))
    folder = Path()
    call_ids = (f"call-{number}" for number in itertools.count(1))
    for line in sys.stdin:
        message = json.loads(line)
        if "id" not in message:
            continue
        method, params = message["method"], message["params"]
        result: dict[str, object] = {}
        if method == "initialize":
            result = {"protocolVersion": 1, "agentCapabilities": {}}
        elif method == "session/new":
            folder = Path(params["cwd"])
            available = [{"modelId": key, "name": name} for key, name in MODELS.items()]
            models = {"availableModels": available, "currentModelId": model}
            result = {"sessionId": SESSION_ID, "models": models}
        elif method == "session/set_model" and params["modelId"] in MODELS:
            model = params["modelId"]
        elif method == "session/prompt":
            _prompt(next(call_ids), params["prompt"], model, folder)
            result = {"stopReason": "end_turn"}
        else:
            error = {"code": -32601, "message": f"unsupported request: {method}"}
            _send(id=message["id"], error=error)
            continue
        _send(id=message["id"], result=result)


if __name__ == "__main__":
    main()
