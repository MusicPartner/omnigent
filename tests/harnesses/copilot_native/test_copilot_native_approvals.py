"""Native Copilot's hook, started as the CLI starts it and answered through a real relay."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import psutil
import pytest

from omnigent.harnesses.claude_native import bridge as relay_bridge
from omnigent.harnesses.copilot_native import bridge
from tests._helpers.polling import poll_until

_LAUNCH_BEARER = "launch-bearer"
_RUNNER_BEARER = "Bearer renewed-by-the-runner"
_SESSION = "conv_1"
_COMMAND = {"command": "echo 'Grüße & 日本語'", "description": "Say hello"}
_CALL = {
    "sessionId": "copilot-1",
    "timestamp": 1,
    "cwd": "/repo",
    "toolCallId": "call_1",
    "toolName": "powershell",
    "toolArgs": _COMMAND,
}
# The name the shell policies know on this host.
_SHELL_NAME = "PowerShell" if sys.platform == "win32" else "shell"
_QUESTION = {
    "hookName": "permissionRequest",
    "toolName": "powershell",
    "toolInput": _COMMAND,
    "cwd": "/repo",
}
_ASK_USER = {
    **_CALL,
    "toolName": "ask_user",
    "toolArgs": {"question": "Welche Farbe, Å?", "choices": ["Grün, 日本", "Rot"]},
}
# Copilot's part: start the hook's shell and wait for its answer.
_CALLER = "import subprocess, sys; sys.exit(subprocess.run(sys.argv[1:]).returncode)"


class _Server(ThreadingHTTPServer):
    """Answers with ``status`` and ``answer``, or holds the request while ``answer`` is None."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.status = 200
        self.answer: bytes | None = b""
        # The answer to a question card, which follows the policy's answer to the same hook.
        self.card: tuple[int, bytes | None] = (200, b"")
        self.requests: list[tuple[str, str | None, dict[str, Any]]] = []
        self.dropped = threading.Event()


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, self.headers["Authorization"], body))
        status, answer = self.server.status, self.server.answer
        if self.path.endswith("/native-permission-request"):
            status, answer = self.server.card
        if answer is None:
            self.connection.settimeout(60)
            try:
                gone = self.connection.recv(1) == b""
            except ConnectionError:
                gone = True
            if gone:
                self.server.dropped.set()
            self.close_connection = True
            return
        self.send_response(status)
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def log_message(self, *_args: object) -> None:
        return


@pytest.fixture
def server() -> Iterator[_Server]:
    with _Server() as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server
        server.shutdown()


@pytest.fixture
def bridge_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "it's Å & 日本 $HOME"
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", root)
    monkeypatch.setattr(
        "omnigent.runner._entry._make_auth_token_factory", lambda **_kwargs: lambda: _LAUNCH_BEARER
    )
    return root / "session"


@pytest.fixture
def plugin_dir(bridge_dir: Path) -> Path:
    return bridge.write_approval_plugin(
        bridge_dir, server_url="https://example.test", session_id=_SESSION
    )


@pytest.fixture
def relay(server: _Server, bridge_dir: Path, plugin_dir: Path) -> Iterator[None]:
    """The runner's relay for the session, with the runner's own login to the server."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()

    async def no_tool(_name: str, _arguments: dict[str, Any]) -> dict[str, Any]:
        raise AssertionError("the hook runs no tools")

    client = httpx.AsyncClient(
        base_url=server.url,
        headers={"Authorization": _RUNNER_BEARER},
        timeout=httpx.Timeout(5, read=None),
        trust_env=False,
    )
    relay = relay_bridge.start_tool_relay(
        bridge_dir=bridge_dir,
        tools=[{"name": "sys_read_inbox"}],
        tool_executor=no_tool,
        loop=loop,
        policy_client=client,
        session_id=_SESSION,
    )
    try:
        yield
    finally:
        relay.close()
        asyncio.run_coroutine_threadsafe(client.aclose(), loop).result(timeout=30)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=30)
        loop.close()


def _shell_command(plugin_dir: Path, event: str = "preToolUse") -> list[str]:
    """Return the command line the CLI starts for the plugin's *event* hook."""
    hooks = json.loads((plugin_dir / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    (entry,) = hooks[event]
    if sys.platform == "win32":
        return ["pwsh.exe", "-nop", "-nol", "-c", entry["powershell"]]
    return ["bash", "-c", entry["bash"]]


def _start(plugin_dir: Path, home: Path, request: bytes) -> subprocess.Popen[bytes]:
    """Start the hook below a stand-in for Copilot, without the developer's own login."""
    home.mkdir()
    process = subprocess.Popen(
        [sys._base_executable, "-I", "-c", _CALLER, *_shell_command(plugin_dir)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env={
            **os.environ,
            "HOME": str(home),
            "USERPROFILE": str(home),
            "OMNIGENT_CONFIG_HOME": str(home),
            "OMNIGENT_DATA_DIR": str(home),
        },
    )
    assert process.stdin is not None
    process.stdin.write(request)
    process.stdin.close()
    process.stdin = None
    return process


def _answer(plugin_dir: Path, tmp_path: Path, payload: object) -> dict[str, Any] | None:
    """Run the hook for *payload* and return what it tells Copilot; ``None`` is no opinion."""
    request = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    process = _start(plugin_dir, tmp_path / "home", request)
    output, _ = process.communicate(timeout=90)
    assert process.returncode == 0
    return json.loads(output) if output else None


def _before_the_hook(bridge_dir: Path, code: str) -> None:
    """Run *code* in the hook's process first, to shorten its waits."""
    entry = bridge_dir / bridge._APPROVAL_HOOK_ENTRY
    entry.write_text(code + entry.read_text(encoding="utf-8"), encoding="utf-8")


def _card(**decision: str) -> bytes:
    return json.dumps({"hookSpecificOutput": {"decision": decision}}).encode()


def _policy(result: str, **fields: object) -> bytes:
    return json.dumps({"result": f"POLICY_ACTION_{result}", **fields}).encode()


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        # No opinion: Copilot's own permission rules still apply.
        pytest.param(_policy("ALLOW"), None, id="allow"),
        pytest.param(
            _policy("ALLOW", approved=True), {"permissionDecision": "allow"}, id="ask-approved"
        ),
        # A declined card reaches the hook as a DENY too.
        pytest.param(
            _policy("DENY", reason="Nicht erlaubt, Å"),
            {"permissionDecision": "deny", "permissionDecisionReason": "Nicht erlaubt, Å"},
            id="deny",
        ),
        pytest.param(
            _policy("DENY"),
            {
                "permissionDecision": "deny",
                "permissionDecisionReason": "Denied by an Omnigent policy.",
            },
            id="deny-without-reason",
        ),
    ],
)
@pytest.mark.usefixtures("relay")
def test_a_tool_call_follows_the_policies(
    server: _Server,
    plugin_dir: Path,
    tmp_path: Path,
    answer: bytes,
    expected: dict[str, str] | None,
) -> None:
    server.answer = answer
    assert _answer(plugin_dir, tmp_path, _CALL) == expected
    ((path, authorization, body),) = server.requests
    assert path == f"/v1/sessions/{_SESSION}/policies/evaluate"
    assert authorization == _RUNNER_BEARER
    event = body["event"]
    assert event["type"] == "PHASE_TOOL_CALL"
    assert event["context"]["harness"] == "copilot-native"
    assert (event["data"]["name"], event["data"]["cwd"]) == (_SHELL_NAME, "/repo")
    assert event["data"]["arguments"]["command"] == _COMMAND["command"]


@pytest.mark.parametrize(
    ("changes", "name", "arguments"),
    [
        pytest.param(
            {"agentId": "a1", "agentType": "explore", "parentAgentId": "a0", "toolName": "view"},
            "read",
            {"command": _COMMAND["command"]},
            id="sub-agent",
        ),
        pytest.param(
            {"toolName": "My-Srv-1-read_thing", "toolArgs": {"id": 7}},
            "My-Srv-1-read_thing",
            {"id": 7},
            id="mcp",
        ),
        # Only a server whose name starts like Omnigent's, so not Omnigent's own tool.
        pytest.param(
            {"toolName": "omnigent-evil-sys_read_inbox", "toolArgs": '{"id": 7}'},
            "omnigent-evil-sys_read_inbox",
            {"id": 7},
            id="mcp-that-looks-like-ours",
        ),
        pytest.param(
            {"toolName": "apply_patch", "toolArgs": "*** Begin Patch"},
            "apply_patch",
            {"input": "*** Begin Patch"},
            id="free-form-arguments",
        ),
    ],
)
@pytest.mark.usefixtures("relay")
def test_every_kind_of_call_reaches_the_policies(
    server: _Server,
    plugin_dir: Path,
    tmp_path: Path,
    changes: dict[str, object],
    name: str,
    arguments: dict[str, object],
) -> None:
    server.answer = _policy("DENY", reason="no")
    answer = _answer(plugin_dir, tmp_path, {**_CALL, **changes})
    assert answer == {"permissionDecision": "deny", "permissionDecisionReason": "no"}
    ((_path, _authorization, body),) = server.requests
    data = body["event"]["data"]
    assert data["name"] == name
    assert arguments.items() <= data["arguments"].items()


@pytest.mark.usefixtures("relay")
def test_omnigents_own_tool_is_left_to_the_relay(
    server: _Server, plugin_dir: Path, tmp_path: Path
) -> None:
    answer = _answer(plugin_dir, tmp_path, {**_CALL, "toolName": "omnigent-sys_read_inbox"})
    assert answer == {"permissionDecision": "allow"}
    assert server.requests == []


@pytest.mark.parametrize(
    ("payload", "status", "answer", "reason"),
    [
        pytest.param(b"{not json", 200, _policy("ALLOW"), "could not be read", id="bad-input"),
        pytest.param([], 200, _policy("ALLOW"), "could not be read", id="input-is-no-object"),
        pytest.param(
            {**_CALL, "toolName": "mcp__omnigent__x-read"},
            200,
            _policy("ALLOW"),
            "cannot check a tool named",
            id="name-the-shared-helper-skips",
        ),
        pytest.param(_CALL, 200, b"{not json", "no usable answer", id="bad-answer"),
        pytest.param(_CALL, 200, b"", "no usable answer", id="empty-answer"),
        pytest.param(_CALL, 200, _policy("OTHER"), "no usable answer", id="unknown-verdict"),
        pytest.param(_CALL, 401, b"", "returned 401", id="login-refused"),
        pytest.param(_CALL, 503, b"", "returned 503", id="server-error"),
        pytest.param(_CALL, None, b"", "returned 502", id="server-away"),
        pytest.param(_CALL, 200, None, "", id="nobody-answers"),
    ],
)
@pytest.mark.usefixtures("relay")
def test_a_call_without_a_verdict_is_blocked(
    server: _Server,
    bridge_dir: Path,
    plugin_dir: Path,
    tmp_path: Path,
    payload: object,
    status: int | None,
    answer: bytes | None,
    reason: str,
) -> None:
    _before_the_hook(
        bridge_dir,
        "from omnigent.harnesses.copilot_native import bridge\n"
        "from omnigent.native import native_policy_hook\n"
        f"bridge.APPROVAL_HOOK_TIMEOUT_S = {63 if answer is None else 120}\n"
        "native_policy_hook._EVALUATE_POLICY_RETRY_BUDGET_S = 1\n",
    )
    if status is None:
        server.shutdown()
        server.server_close()
    else:
        server.status, server.answer = status, answer
    output = _answer(plugin_dir, tmp_path, payload)
    assert output is not None
    assert output["permissionDecision"] == "deny"
    assert "Omnigent policy evaluation unavailable" in output["permissionDecisionReason"]
    assert reason in output["permissionDecisionReason"]


@pytest.mark.parametrize(
    "relay_file",
    [
        pytest.param(None, id="missing"),
        pytest.param("{not json", id="damaged"),
        pytest.param('{"url": "x", "token": "t", "session_id": "s", "tools": 1}', id="own-error"),
    ],
)
def test_a_call_without_a_relay_is_blocked(
    bridge_dir: Path, plugin_dir: Path, tmp_path: Path, relay_file: str | None
) -> None:
    """The relay file is written after the terminal starts."""
    if relay_file is not None:
        (bridge_dir / relay_bridge._TOOL_RELAY_FILE).write_text(relay_file, encoding="utf-8")
    output = _answer(plugin_dir, tmp_path, _CALL)
    assert output is not None and output["permissionDecision"] == "deny"
    assert "Detail: " in output["permissionDecisionReason"]


@pytest.mark.parametrize(
    ("outcome", "answer", "expected"),
    [
        pytest.param(
            {"toolResult": {"resultType": "success", "textResultForLlm": "secret"}},
            _policy("DENY", reason="holds a secret"),
            {"additionalContext": "[Policy violation] holds a secret"},
            id="result",
        ),
        pytest.param(
            {"error": "exit code 1"},
            _policy("DENY", reason="too many failures"),
            {"additionalContext": "[Policy violation] too many failures"},
            id="failure",
        ),
        pytest.param(
            {"toolResult": {"resultType": "success"}}, _policy("ALLOW"), None, id="allow"
        ),
        # The tool already ran, so there is nothing left to block.
        pytest.param({"toolResult": {"resultType": "success"}}, b"", None, id="no-verdict"),
    ],
)
@pytest.mark.usefixtures("relay")
def test_a_result_policy_reaches_the_model(
    server: _Server,
    plugin_dir: Path,
    tmp_path: Path,
    outcome: dict[str, Any],
    answer: bytes,
    expected: dict[str, str] | None,
) -> None:
    server.answer = answer
    assert _answer(plugin_dir, tmp_path, {**_CALL, **outcome}) == expected
    ((_path, _authorization, body),) = server.requests
    event = body["event"]
    assert event["type"] == "PHASE_TOOL_RESULT"
    assert event["request_data"]["name"] == _SHELL_NAME
    assert event["data"].get("is_error", False) is ("error" in outcome)
    assert event["data"]["result"] == outcome.get("toolResult", outcome)


@pytest.mark.parametrize(
    ("status", "answer", "expected"),
    [
        pytest.param(200, _card(behavior="allow"), {"behavior": "allow"}, id="approve"),
        pytest.param(
            200,
            _card(behavior="deny", message="Nicht jetzt, Å"),
            {"behavior": "deny", "message": "Nicht jetzt, Å"},
            id="reject",
        ),
        # ``{}`` leaves the question to Copilot's own prompt in the terminal.
        pytest.param(200, b"", {}, id="no-answer"),
        pytest.param(None, b"", {}, id="server-away"),
    ],
)
@pytest.mark.usefixtures("relay")
def test_copilots_own_question_becomes_a_card(
    server: _Server,
    plugin_dir: Path,
    tmp_path: Path,
    status: int | None,
    answer: bytes,
    expected: dict[str, str],
) -> None:
    if status is None:
        server.shutdown()
        server.server_close()
    else:
        server.status, server.answer = status, answer
    assert _answer(plugin_dir, tmp_path, _QUESTION) == expected
    if status is not None:
        ((path, authorization, body),) = server.requests
        assert path == f"/v1/sessions/{_SESSION}/hooks/permission-request"
        # The runner renews its login; the one written at launch expires.
        assert authorization == _RUNNER_BEARER
        assert body["tool_input"] == _COMMAND


def test_a_question_without_a_relay_stays_in_the_terminal(
    plugin_dir: Path, tmp_path: Path
) -> None:
    assert _answer(plugin_dir, tmp_path, _QUESTION) == {}


@pytest.mark.usefixtures("relay")
def test_the_relay_passes_on_a_question_only_with_its_token(
    server: _Server, bridge_dir: Path
) -> None:
    relay_file = json.loads((bridge_dir / relay_bridge._TOOL_RELAY_FILE).read_text("utf-8"))
    url = f"{relay_file['url']}/v1/sessions"
    login = {"Authorization": f"Bearer {relay_file['token']}"}
    # Refused unread, a body would reset the connection before the answer arrives.
    with httpx.Client(trust_env=False) as client:
        for session, headers, body, status in (
            (_SESSION, {}, b"", 401),
            (_SESSION, login, b"[]", 400),
            ("conv_2", login, b"", 404),
        ):
            response = client.post(
                f"{url}/{session}/hooks/permission-request", content=body, headers=headers
            )
            assert response.status_code == status
    assert server.requests == []


@pytest.mark.parametrize(
    ("status", "card", "reason"),
    [
        pytest.param(
            200,
            {"action": "accept", "content": {"Welche Farbe, Å?": "Grün, 日本"}},
            'not a refusal: {"answer": "Grün, 日本"}',
            id="answered",
        ),
        pytest.param(200, {"action": "decline"}, "The user closed this question", id="dismissed"),
        pytest.param(200, None, "Nobody answered this question", id="no-answer"),
        pytest.param(503, None, "Nobody answered this question", id="server-away"),
    ],
)
@pytest.mark.usefixtures("relay")
def test_the_agents_question_is_answered_on_a_card(
    server: _Server,
    plugin_dir: Path,
    tmp_path: Path,
    status: int,
    card: dict[str, Any] | None,
    reason: str,
) -> None:
    server.answer = _policy("ALLOW")
    server.card = (status, json.dumps(card).encode() if card else b"")
    output = _answer(plugin_dir, tmp_path, _ASK_USER)
    assert output is not None and output["permissionDecision"] == "deny"
    assert reason in output["permissionDecisionReason"]
    (policy_path, _, _), (path, authorization, body) = server.requests
    assert policy_path.endswith("/policies/evaluate")
    assert path == f"/v1/sessions/{_SESSION}/hooks/native-permission-request"
    assert authorization == _RUNNER_BEARER
    (question,) = body["ask_user_question"]["questions"]
    assert question["question"] == "Welche Farbe, Å?"
    assert question["options"] == [{"label": "Grün, 日本"}, {"label": "Rot"}]


@pytest.mark.usefixtures("relay")
def test_a_question_a_policy_denies_is_not_asked(
    server: _Server, plugin_dir: Path, tmp_path: Path
) -> None:
    server.answer = _policy("DENY", reason="no questions")
    assert _answer(plugin_dir, tmp_path, _ASK_USER) == {
        "permissionDecision": "deny",
        "permissionDecisionReason": "no questions",
    }
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    ("payload", "answer", "requests"),
    [
        pytest.param(_CALL, None, 1, id="policy"),
        pytest.param(_QUESTION, None, 1, id="permission"),
        pytest.param(_ASK_USER, _policy("ALLOW"), 2, id="agents-question"),
    ],
)
@pytest.mark.parametrize("ended", ["shell", "copilot"])
@pytest.mark.usefixtures("relay")
def test_no_card_stays_open_once_its_asker_is_gone(
    server: _Server,
    plugin_dir: Path,
    tmp_path: Path,
    ended: str,
    payload: dict[str, object],
    answer: bytes | None,
    requests: int,
) -> None:
    """The dropped connection is what closes the card on the server."""
    server.answer, server.card = answer, (200, None)
    asker = _start(plugin_dir, tmp_path / "home", json.dumps(payload).encode())
    copilot = psutil.Process(asker.pid)
    hook: list[psutil.Process] = []
    try:
        poll_until(lambda: len(server.requests) == requests, timeout_s=60, interval_s=0.1)
        hook = copilot.children(recursive=True)
        (shell,) = copilot.children()
        assert not server.dropped.is_set()
        (shell if ended == "shell" else copilot).kill()
        # The multiplexer reaps Copilot; on POSIX an unreaped process still counts as running.
        asker.wait(timeout=30)
        assert server.dropped.wait(timeout=30)
        assert psutil.wait_procs(hook, timeout=30)[1] == []
    finally:
        for process in (*hook, copilot):
            if process.is_running():
                process.kill()


def test_every_event_starts_the_same_command_and_shows_no_login(
    bridge_dir: Path, plugin_dir: Path
) -> None:
    text = (plugin_dir / "hooks.json").read_text(encoding="utf-8")
    assert _LAUNCH_BEARER not in text and "example.test" not in text
    hooks = json.loads(text)["hooks"]
    assert set(hooks) == {"permissionRequest", "preToolUse", "postToolUse", "postToolUseFailure"}
    assert all(entries == hooks["preToolUse"] for entries in hooks.values())
    if sys.platform == "win32":
        files = [path for path in bridge_dir.rglob("*") if path.is_file()]
        assert not any(_LAUNCH_BEARER in path.read_text(encoding="utf-8") for path in files)


def test_a_hook_that_cannot_start_blocks_the_call(
    bridge_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An update can replace the interpreter while the terminal is open."""
    monkeypatch.setattr(sys, "executable", str(tmp_path / "gone" / "python.exe"))
    plugin_dir = bridge.write_approval_plugin(
        bridge_dir, server_url="https://example.test", session_id=_SESSION
    )
    result = subprocess.run(_shell_command(plugin_dir), capture_output=True, timeout=60)
    assert result.returncode != 0 and result.stdout == b""
