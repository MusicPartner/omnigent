"""Native Copilot's hooks, sent over HTTP as the CLI sends them and answered by a real relay.

The requests are those of Copilot CLI 1.0.129. It runs the call after an empty answer, one that is
no JSON, or its timeout; it blocks the call after any HTTP error. ``_hook`` checks the first two.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import socket
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import httpx
import pytest

from omnigent._fork import copilot_native_hook_watch, copilot_native_modes
from omnigent._fork import copilot_native_hooks as hooks
from omnigent._fork import copilot_native_questions as questions
from omnigent._fork.copilot_manual_tools import ASKED_IN_PLAN
from omnigent._fork.copilot_modes import PLAN_DECLINED
from omnigent._fork.copilot_native_approvals import hooks_of
from omnigent._fork.copilot_native_modes import Modes
from omnigent._fork.copilot_native_open_calls import no_calls_yet, no_question_can_come
from omnigent.harnesses.claude_native import bridge as relay_bridge
from omnigent.harnesses.copilot_native import bridge
from omnigent.harnesses.cursor_native import bridge as cursor_bridge
from omnigent.native import native_policy_hook
from tests._helpers.polling import poll_until

_RUNNER_BEARER = "Bearer renewed-by-the-runner"
_SESSION = "conv_1"
_COMMAND = {"command": "echo 'Grüße & 日本語'", "description": "Say hello"}
_CALL: dict[str, Any] = {
    "sessionId": "copilot-1",
    "timestamp": 1,
    "cwd": "/repo",
    "toolCallId": "call_1",
    "toolName": "powershell",
    "toolArgs": _COMMAND,
}
# The name the shell policies know on this host.
_SHELL_NAME = "PowerShell" if os.name == "nt" else "shell"
_QUESTION: dict[str, Any] = {
    "hookName": "permissionRequest",
    "sessionId": "copilot-1",
    "timestamp": 1,
    "cwd": "/repo",
    "toolName": "powershell",
    "toolInput": {"command": _COMMAND["command"]},
    "permissionSuggestions": [],
}
_ASK_USER = {
    **_CALL,
    "toolName": "ask_user",
    "toolArgs": {"question": "Welche Farbe, Å?", "choices": ["Grün, 日本", "Rot"]},
}
_OWN_CALL = {**_CALL, "toolName": "omnigent-sys_read_inbox", "toolArgs": {"id": 7}}
_OWN_QUESTION = {**_QUESTION, "toolName": "omnigent/sys_read_inbox", "toolInput": {"id": 7}}
_SUB_AGENT = {"agentId": "a1", "agentType": "explore", "parentAgentId": "a0"}
_OFFERED = ("sys_read_inbox", "sys_scheduled_task_create", "sys_call_async", *ASKED_IN_PLAN)
_WAITING = [
    pytest.param("preToolUse", _CALL, "policies/evaluate", id="policy"),
    pytest.param("permissionRequest", _QUESTION, "permission-request", id="permission"),
    pytest.param("preToolUse", _ASK_USER, "native-permission-request", id="agents-question"),
]
_UNANSWERED = {"behavior": "deny", "message": hooks._NOT_APPROVED}
_RECORDED = {"agent": "interactive", "plan": "plan", "autopilot": "autopilot"}
_Answer = tuple[int, bytes | None]


def _policy(result: str, **fields: object) -> bytes:
    return json.dumps({"result": f"POLICY_ACTION_{result}", **fields}).encode()


def _card(**decision: str | bool) -> bytes:
    return json.dumps({"hookSpecificOutput": {"decision": decision}}).encode()


class _Server(ThreadingHTTPServer):
    """Omnigent's server: one answer per route, or a held request where the answer is None."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.answers: dict[str, _Answer | Callable[[dict[str, Any]], _Answer]] = {
            "policies/evaluate": (200, _policy("ALLOW")),
            "permission-request": (200, _card(behavior="deny", message="asked")),
            "native-permission-request": (200, b""),
        }
        self.requests: list[tuple[str, str | None, dict[str, Any]]] = []
        self.dropped = threading.Event()
        self.cuts = False

    def routes(self) -> list[str]:
        return [route for route, _login, _body in self.requests]


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        route = self.path.removeprefix(f"/v1/sessions/{_SESSION}/").removeprefix("hooks/")
        self.server.requests.append((route, self.headers["Authorization"], body))
        answer = self.server.answers[route]
        status, content = answer(body) if callable(answer) else answer
        if content is None and self.server.cuts:
            self.connection.shutdown(socket.SHUT_RDWR)
            self.close_connection = True
            return
        if content is None:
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
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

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
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "it's Å & 日本 $HOME")
    bridge_dir = bridge.bridge_dir_for_session_id(_SESSION)
    bridge.prepare_bridge_files(bridge_dir)
    return bridge_dir


class _Relays:
    """Starts relays the way the runner does and records what reaches their tools."""

    def __init__(self, server: _Server) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.client = httpx.AsyncClient(
            base_url=server.url,
            headers={"Authorization": _RUNNER_BEARER},
            timeout=httpx.Timeout(5, read=None),
            trust_env=False,
        )
        self.relays: list[Any] = []
        # The mark each call of our own tools carries to the server.
        self.marks: list[str | None] = []

    def start(self, bridge_dir: Path) -> Any:
        async def tool(_name: str, _arguments: dict[str, Any]) -> dict[str, Any]:
            self.marks.append(hooks.checked_call.get())
            return {"output": "ok"}

        relay = relay_bridge.start_tool_relay(
            bridge_dir=bridge_dir,
            tools=[{"name": name} for name in _OFFERED],
            tool_executor=tool,
            loop=self.loop,
            policy_client=self.client,
            session_id=_SESSION,
        )
        self.relays.append(relay)
        return relay

    def close(self) -> None:
        for relay in self.relays:
            if not relay._closed.is_set():
                relay.close()
        asyncio.run_coroutine_threadsafe(self.client.aclose(), self.loop).result(timeout=30)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout=30)
        self.loop.close()


@pytest.fixture
def record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Write into Copilot's log which modes it is in."""
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot"))
    events_file = bridge.copilot_events_file("copilot-1")
    events_file.parent.mkdir(parents=True)

    def write(*, permission: str | None, execution: str = "agent") -> None:
        recorded = {"manual": "off", "assisted": "auto", "allow-all": "on"}
        # A person types it some time after the launch.
        at = (datetime.now(UTC) + timedelta(seconds=1)).isoformat()
        changed = {"newMode": _RECORDED[execution]}
        lines = [{"type": "session.mode_changed", "timestamp": at, "data": changed}]
        if permission is not None:
            mode = {"allowAllPermissionMode": recorded[permission]}
            lines.append({"type": "session.permissions_changed", "timestamp": at, "data": mode})
        events_file.write_text("".join(json.dumps(line) + "\n" for line in lines), "utf-8")

    return write


@pytest.fixture
def relays(server: _Server) -> Iterator[_Relays]:
    relays = _Relays(server)
    yield relays
    relays.close()


@pytest.fixture
def relay(relays: _Relays, bridge_dir: Path) -> Any:
    return relays.start(bridge_dir)


@pytest.fixture
def plugin(relay: Any, bridge_dir: Path) -> dict[str, dict[str, Any]]:
    """What the CLI reads from the plugin when it starts: the one hook of each event."""
    plugin_dir = bridge.write_approval_plugin(bridge_dir, server_url="", session_id=_SESSION)
    text = (plugin_dir / "hooks.json").read_text(encoding="utf-8")
    return {event: entry for event, (entry,) in json.loads(text)["hooks"].items()}


def _send(
    plugin: dict[str, dict[str, Any]], event: str, payload: object, timeout_s: float = 60
) -> httpx.Response:
    entry = plugin[event]
    content = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return httpx.post(
        entry["url"],
        headers={**entry["headers"], "Content-Type": "application/json"},
        content=content,
        timeout=timeout_s,
        trust_env=False,
    )


def _hook(plugin: dict[str, dict[str, Any]], event: str, payload: object) -> dict[str, Any]:
    response = _send(plugin, event, payload)
    assert response.status_code == 200
    answer = response.json()
    assert isinstance(answer, dict)
    return answer


def _call_own_tool(relay: Any, name: str, arguments: dict[str, Any]) -> None:
    """Do what Omnigent's own MCP server does when Copilot runs one of its tools."""
    response = httpx.post(
        f"{relay._advertised_url}/tool",
        headers=hooks.hook_headers(relay),
        json={"name": name, "arguments": arguments},
        timeout=30,
        trust_env=False,
    )
    assert response.status_code == 200


# What Copilot is told


@pytest.mark.parametrize("arguments", [_COMMAND, json.dumps(_COMMAND)], ids=["object", "text"])
@pytest.mark.parametrize(
    ("verdict", "expected"),
    [
        # Copilot's own permission rules still apply.
        pytest.param(_policy("ALLOW"), {}, id="allow"),
        pytest.param(_policy("ALLOW", approved=True), {}, id="approved"),
        # A declined card reaches the hook as a DENY too.
        pytest.param(
            _policy("DENY", reason="Nicht erlaubt, Å"),
            {"permissionDecision": "deny", "permissionDecisionReason": "Nicht erlaubt, Å"},
            id="deny",
        ),
        # Copilot would run the original arguments.
        *(
            pytest.param(
                _policy("ALLOW", data={"command": "echo ok"}, **approved),
                {
                    "permissionDecision": "deny",
                    "permissionDecisionReason": "A policy changed this call, but GitHub "
                    "Copilot can only run it unchanged, so it did not run. "
                    "Change the call to what the policy allows.",
                },
                id=name,
            )
            for name, approved in (("changed", {}), ("changed-and-approved", {"approved": True}))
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
def test_a_tool_call_follows_the_policies(
    server: _Server,
    plugin: dict[str, dict[str, Any]],
    verdict: bytes,
    expected: dict[str, str],
    arguments: object,
) -> None:
    server.answers["policies/evaluate"] = (200, verdict)
    assert _hook(plugin, "preToolUse", {**_CALL, "toolArgs": arguments}) == expected
    ((route, login, body),) = server.requests
    assert (route, login) == ("policies/evaluate", _RUNNER_BEARER)
    event = body["event"]
    assert event["type"] == "PHASE_TOOL_CALL"
    assert event["context"]["harness"] == "copilot-native"
    assert (event["data"]["name"], event["data"]["cwd"]) == (_SHELL_NAME, "/repo")
    assert event["data"]["arguments"]["command"] == _COMMAND["command"]


@pytest.mark.parametrize(
    ("changes", "name", "arguments"),
    [
        pytest.param(
            {**_SUB_AGENT, "toolName": "view", "toolArgs": {"path": "a"}},
            "read",
            {"path": "a"},
            id="sub-agent",
        ),
        pytest.param(
            {"toolName": "My-Srv-1-read_thing", "toolArgs": {"id": 7}},
            "My-Srv-1-read_thing",
            {"id": 7},
            id="mcp",
        ),
        # The policies know Omnigent's own tools by the name the server uses.
        pytest.param(
            {"toolName": "omnigent-sys_read_inbox", "toolArgs": {"id": 7}},
            "sys_read_inbox",
            {"id": 7},
            id="our-own-tool",
        ),
        pytest.param(
            {**_SUB_AGENT, "toolName": "omnigent-sys_read_inbox", "toolArgs": {"id": 7}},
            "omnigent-sys_read_inbox",
            {"id": 7},
            id="a-repositorys-server-with-our-name",
        ),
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
def test_no_call_gets_past_the_policies(
    server: _Server,
    plugin: dict[str, dict[str, Any]],
    changes: dict[str, object],
    name: str,
    arguments: dict[str, object],
) -> None:
    server.answers["policies/evaluate"] = (200, _policy("DENY", reason="no"))
    answer = _hook(plugin, "preToolUse", {**_CALL, **changes})
    assert answer == {"permissionDecision": "deny", "permissionDecisionReason": "no"}
    ((_route, _login, body),) = server.requests
    data = body["event"]["data"]
    assert data["name"] == name
    assert arguments.items() <= data["arguments"].items()


@pytest.mark.parametrize(
    ("payload", "answer", "reason"),
    [
        pytest.param(b"{not json", (200, _policy("ALLOW")), "could not be read", id="bad-input"),
        pytest.param([], (200, _policy("ALLOW")), "could not be read", id="input-is-no-object"),
        pytest.param(b"", (200, _policy("ALLOW")), "could not be read", id="no-input"),
        pytest.param(
            {**_CALL, "toolName": "mcp__omnigent__x-read"},
            (200, _policy("ALLOW")),
            "cannot check a tool named",
            id="name-the-shared-helper-skips",
        ),
        pytest.param(
            {**_CALL, "cwd": None}, (200, _policy("ALLOW")), "in which folder", id="no-folder"
        ),
        pytest.param(
            {**_CALL, "toolArgs": {"command": "\ud800"}},
            (200, _policy("ALLOW")),
            "UnicodeEncodeError",
            id="lone-surrogate",
        ),
        pytest.param(_CALL, (200, b"{not json"), "no usable answer", id="bad-answer"),
        pytest.param(_CALL, (200, b""), "no usable answer", id="empty-answer"),
        pytest.param(_CALL, (200, _policy("OTHER")), "no usable answer", id="unknown-verdict"),
        pytest.param(_CALL, (401, b""), "returned 401", id="login-refused"),
        pytest.param(_CALL, (302, b""), "returned 302", id="redirect"),
        pytest.param(_CALL, (503, b""), "returned 503", id="server-error"),
        pytest.param(_CALL, None, "could not be reached", id="server-away"),
    ],
)
def test_a_call_without_a_verdict_is_denied(
    server: _Server,
    plugin: dict[str, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    payload: object,
    answer: _Answer | None,
    reason: str,
) -> None:
    monkeypatch.setattr(native_policy_hook, "_EVALUATE_POLICY_RETRY_BUDGET_S", 0.5)
    if answer is None:
        server.shutdown()
        server.server_close()
    else:
        server.answers["policies/evaluate"] = answer
    output = _hook(plugin, "preToolUse", payload)
    assert output["permissionDecision"] == "deny"
    assert "Omnigent policy evaluation unavailable" in output["permissionDecisionReason"]
    assert reason in output["permissionDecisionReason"]


@pytest.mark.parametrize(("payload", "warns"), [(hooks.START_CHECK, False), (b"{not json", True)])
def test_the_check_at_a_start_is_denied_without_a_warning(
    plugin: dict[str, dict[str, Any]],
    caplog: pytest.LogCaptureFixture,
    payload: object,
    warns: bool,
) -> None:
    assert _hook(plugin, "preToolUse", payload)["permissionDecision"] == "deny"
    assert ("has no verdict" in caplog.text) is warns


def test_a_short_outage_of_the_server_is_waited_out(
    server: _Server, plugin: dict[str, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(native_policy_hook, "_EVALUATE_POLICY_RETRY_INITIAL_BACKOFF_S", 0.05)
    server.answers["policies/evaluate"] = lambda _body: (
        (503, b"") if len(server.requests) < 3 else (200, _policy("DENY", reason="no"))
    )
    assert _hook(plugin, "preToolUse", _CALL)["permissionDecisionReason"] == "no"
    # The same card, should the first attempt have raised one.
    assert len({body["_omnigent_elicitation_id"] for _route, _login, body in server.requests}) == 1


@pytest.mark.parametrize("gone", ["cut", "away"])
@pytest.mark.parametrize(
    ("event", "call", "route", "accepted", "expected"),
    [
        pytest.param(
            "permissionRequest",
            _QUESTION,
            "permission-request",
            _card(behavior="allow"),
            {"behavior": "allow"},
            id="permission",
        ),
        pytest.param(
            "preToolUse",
            _ASK_USER,
            "native-permission-request",
            b'{"action": "accept", "content": {"Welche Farbe, \\u00c5?": "Rot"}}',
            {
                "permissionDecision": "deny",
                "permissionDecisionReason": questions._ANSWERED + '{"answer": "Rot"}',
            },
            id="agents-question",
        ),
    ],
)
def test_a_question_stays_open_while_the_server_is_away(
    server: _Server,
    plugin: dict[str, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    event: str,
    call: dict[str, Any],
    route: str,
    accepted: bytes,
    expected: dict[str, str],
    gone: str,
) -> None:
    monkeypatch.setattr(native_policy_hook, "_EVALUATE_POLICY_RETRY_INITIAL_BACKOFF_S", 0.05)
    asked: list[dict[str, Any]] = []
    back = threading.Event()

    def answer(body: dict[str, Any]) -> _Answer:
        asked.append(body)
        if back.is_set():
            return 200, accepted
        # A broken connection, or what a proxy says for a server that restarts.
        return (0, None) if gone == "cut" else (503, b"")

    server.answers[route] = answer
    server.cuts = gone == "cut"
    with ThreadPoolExecutor(1) as copilot:
        output = copilot.submit(_hook, plugin, event, call)
        while len(asked) < 3:
            time.sleep(0.01)
            # Neither an approval nor a refusal reached Copilot.
            assert not output.done()
        back.set()
        assert output.result(timeout=30) == expected
    ids = {body.get("elicitation_id", body.get("_omnigent_elicitation_id")) for body in asked}
    # The server joins a repeated request to the card that is still open.
    assert len(ids) == 1 and None not in ids


@pytest.mark.parametrize("event", hooks.EVENTS)
def test_an_own_fault_is_an_http_error(
    plugin: dict[str, dict[str, Any]], monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    """Copilot blocks the call then; an empty or unreadable answer would let it run."""

    def fault(*_args: object) -> None:
        raise RuntimeError("a bug")

    monkeypatch.setattr(hooks, "_Wait", fault)
    assert _send(plugin, event, _CALL).status_code == 500


def test_a_message_learns_from_the_hooks_which_calls_are_open(
    server: _Server, plugin: dict[str, dict[str, Any]], bridge_dir: Path
) -> None:
    no_calls_yet(bridge_dir)
    call = {**_CALL, "toolCallId": "call_1"}
    _hook(plugin, "preToolUse", call)
    assert not no_question_can_come(bridge_dir, 60.0)
    _hook(plugin, "postToolUse", {**call, "toolResult": {"textResultForLlm": "done"}})
    assert no_question_can_come(bridge_dir, 60.0)


def test_a_request_without_the_token_is_refused(
    server: _Server, plugin: dict[str, dict[str, Any]]
) -> None:
    for event, entry in plugin.items():
        # Refused unread, a body would reset the connection before the answer arrives.
        response = httpx.post(entry["url"], headers={"Authorization": "x"}, trust_env=False)
        assert response.status_code == 401, event
    assert server.requests == []


@pytest.mark.parametrize(("event", "payload", "route"), _WAITING)
def test_an_open_card_is_denied_before_copilot_gives_up(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    event: str,
    payload: dict[str, Any],
    route: str,
) -> None:
    timeout_s = native_policy_hook.POLICY_HOOK_DEADLINE_MARGIN_S + 1
    monkeypatch.setattr(bridge, "APPROVAL_HOOK_TIMEOUT_S", timeout_s)
    server.answers[route] = (200, None)
    started = time.monotonic()
    assert "deny" in _hook(plugin, event, payload).values()
    assert 1 <= time.monotonic() - started < timeout_s / 2
    assert server.dropped.wait(timeout=10)


# What ends a wait


@pytest.mark.parametrize(("event", "payload", "route"), _WAITING)
def test_stop_frees_copilot_and_closes_the_card(
    server: _Server,
    bridge_dir: Path,
    plugin: dict[str, dict[str, Any]],
    event: str,
    payload: dict[str, Any],
    route: str,
) -> None:
    server.answers[route] = (200, None)
    with ThreadPoolExecutor() as pool:
        asked = pool.submit(_hook, plugin, event, payload)
        poll_until(lambda: route in server.routes(), timeout_s=30, interval_s=0.02)
        assert not server.dropped.is_set()
        stopped = time.monotonic()
        # Written by the Stop of copilot_native_pane.
        (bridge_dir / "stop").write_text("1", encoding="utf-8")
        answer = asked.result(timeout=30)
    assert time.monotonic() - stopped < 2
    assert "deny" in answer.values()
    assert "The user stopped this turn." in answer.values()
    # The dropped connection is what closes the card on the server.
    assert server.dropped.wait(timeout=10)

    # The next message, a moment later, works as before.
    server.answers[route] = (200, _policy("ALLOW") if route == "policies/evaluate" else b"")
    later = time.time() - hooks._STOP_REACH_S
    os.utime(bridge_dir / "stop", (later, later))
    assert "The user stopped this turn." not in _hook(plugin, event, payload).values()


def test_stop_wins_when_the_approval_arrives_in_the_same_poll(
    relay: Any, bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = hooks._Wait(relay, lambda: False)
    approval: Future[bool] = Future()

    def stop_then_approve(*_args: object, **_kwargs: object) -> None:
        (bridge_dir / "stop").write_text("1", encoding="utf-8")
        approval.set_result(True)

    monkeypatch.setattr("concurrent.futures.wait", stop_then_approve)
    with pytest.raises(hooks._EndedError, match="The user stopped this turn"):
        waiting.until(approval)


def test_a_call_sent_just_after_stop_does_not_wait(
    server: _Server, bridge_dir: Path, plugin: dict[str, dict[str, Any]]
) -> None:
    """Stop is recorded before its Ctrl+C, and a call can start between the two."""
    server.answers["policies/evaluate"] = (200, None)
    (bridge_dir / "stop").write_text("1", encoding="utf-8")
    answer = _hook(plugin, "preToolUse", _CALL)
    assert answer["permissionDecisionReason"] == "The user stopped this turn."


@pytest.mark.parametrize(("event", "payload", "route"), _WAITING)
def test_no_card_stays_open_once_copilot_is_gone(
    server: _Server,
    plugin: dict[str, dict[str, Any]],
    event: str,
    payload: dict[str, Any],
    route: str,
) -> None:
    server.answers[route] = (200, None)
    with pytest.raises(httpx.ReadTimeout):
        _send(plugin, event, payload, timeout_s=1)
    assert server.dropped.wait(timeout=10)


def test_the_end_of_the_session_ends_a_wait(
    server: _Server, relay: Any, plugin: dict[str, dict[str, Any]]
) -> None:
    server.answers["policies/evaluate"] = (200, None)
    with ThreadPoolExecutor() as pool:
        asked = pool.submit(_hook, plugin, "preToolUse", _CALL)
        poll_until(lambda: bool(server.requests), timeout_s=30, interval_s=0.02)
        relay.close()
        assert asked.result(timeout=30)["permissionDecision"] == "deny"
    # Another session's relay may have the port by now; it does not know this token.
    with contextlib.suppress(httpx.TransportError):
        assert _send(plugin, "preToolUse", _CALL).status_code == 401


def test_three_calls_at_once_get_their_own_verdicts(
    server: _Server, plugin: dict[str, dict[str, Any]]
) -> None:
    together = threading.Barrier(3)

    def verdict(body: dict[str, Any]) -> _Answer:
        together.wait(timeout=30)
        command = body["event"]["data"]["arguments"]["command"]
        return 200, _policy("DENY" if command == "two" else "ALLOW", reason=command)

    server.answers["policies/evaluate"] = verdict
    calls = [{**_CALL, "toolArgs": {"command": command}} for command in ("one", "two", "three")]
    with ThreadPoolExecutor() as pool:
        answers = list(pool.map(lambda call: _hook(plugin, "preToolUse", call), calls))
    denied = {"permissionDecision": "deny", "permissionDecisionReason": "two"}
    assert answers == [{}, denied, {}]


# One question for each call


@pytest.mark.parametrize(
    ("changes", "question"),
    [
        pytest.param({}, {}, id="shell"),
        pytest.param(
            {"toolName": "my-srv-read", "toolArgs": {"id": 7}},
            {"toolName": "my-srv/read", "toolInput": {"id": 7}},
            id="mcp",
        ),
        pytest.param(
            {"toolName": "create", "toolArgs": {"path": "/repo/x/new.txt", "file_text": "x\n"}},
            {
                "toolName": "edit",
                "toolInput": {
                    "file_path": "/repo/x/new.txt",
                    "diff": "\ndiff --git a/x b/x\n--- a/dev/null\n+++ b/x\n@@ -1,0 +1,1 @@\n+x\n",
                },
            },
            id="file",
        ),
    ],
)
def test_an_approved_call_is_not_asked_again(
    server: _Server,
    plugin: dict[str, dict[str, Any]],
    changes: dict[str, Any],
    question: dict[str, Any],
) -> None:
    server.answers["policies/evaluate"] = (200, _policy("ALLOW", approved=True))
    assert _hook(plugin, "preToolUse", {**_CALL, **changes}) == {}
    asked = {**_QUESTION, **question}
    assert _hook(plugin, "permissionRequest", asked) == {"behavior": "allow"}
    assert server.routes() == ["policies/evaluate"]
    # The approval was for that one call.
    assert _hook(plugin, "permissionRequest", asked) == {"behavior": "deny", "message": "asked"}


def test_a_changed_or_unapproved_call_is_asked(
    server: _Server, plugin: dict[str, dict[str, Any]]
) -> None:
    asked = {"behavior": "deny", "message": "asked"}
    assert _hook(plugin, "preToolUse", _CALL) == {}
    assert _hook(plugin, "permissionRequest", _QUESTION) == asked
    # A hook in an agent file can change the command after the approval.
    server.answers["policies/evaluate"] = (200, _policy("ALLOW", approved=True))
    assert _hook(plugin, "preToolUse", _CALL) == {}
    changed = {**_QUESTION, "toolInput": {"command": "TWO"}}
    assert _hook(plugin, "permissionRequest", changed) == asked


def _answer_with_remember(server: _Server) -> None:
    server.answers["permission-request"] = (200, _card(behavior="allow", remember=True))


def _asked_for(server: _Server) -> list[Any]:
    """What each card since the last look offered to remember."""
    offered = [
        body.get("remember_tool")
        for route, _login, body in server.requests
        if route == "permission-request"
    ]
    server.requests.clear()
    return offered


def test_a_tool_allowed_for_the_session_is_not_asked_about_but_still_judged(
    server: _Server, relay: Any, plugin: dict[str, dict[str, Any]], tmp_path: Path
) -> None:
    allowed = {"behavior": "allow"}
    _answer_with_remember(server)
    # Without the policies' verdict on the call nothing is offered, and so nothing remembered.
    assert _hook(plugin, "permissionRequest", _QUESTION) == allowed
    assert _asked_for(server) == [None]
    _hook(plugin, "preToolUse", _CALL)
    assert _hook(plugin, "permissionRequest", _QUESTION) == allowed
    assert _asked_for(server) == ["powershell"]

    other = {"command": "Get-Date"}
    _hook(plugin, "preToolUse", {**_CALL, "toolArgs": other})
    assert server.routes() == ["policies/evaluate"]
    assert _hook(plugin, "permissionRequest", {**_QUESTION, "toolInput": other}) == allowed
    assert _asked_for(server) == []
    # A hook in an agent file changed the command after the policies saw it.
    _hook(plugin, "preToolUse", _CALL)
    changed = {**_QUESTION, "toolInput": {"command": "TWO"}}
    _hook(plugin, "permissionRequest", changed)
    assert _asked_for(server) == [None]
    server.answers["policies/evaluate"] = (200, _policy("DENY", reason="no"))
    assert _hook(plugin, "preToolUse", _CALL)["permissionDecision"] == "deny"

    server.answers["policies/evaluate"] = (200, _policy("ALLOW"))
    hooks_of(relay._bridge_dir).launched(tmp_path, None)
    server.requests.clear()
    _hook(plugin, "preToolUse", _CALL)
    _hook(plugin, "permissionRequest", _QUESTION)
    assert _asked_for(server) == ["powershell"]


@pytest.mark.parametrize(
    ("tool", "asked", "mode", "offered"),
    [
        ("files-read", "files/read", None, "files/read"),
        ("files-read", "files/read", "manual", "files/read"),
        ("files-read", "files/read", "assisted", None),
        ("create", "create", None, None),
    ],
)
def test_which_calls_can_be_allowed_for_the_session(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    tool: str,
    asked: str,
    mode: str | None,
    offered: str | None,
) -> None:
    hooks_of(relay._bridge_dir).modes = Modes(mode) if mode else None
    arguments = {"path": "a.txt"}
    for _again in range(2):
        _hook(plugin, "preToolUse", {**_CALL, "toolName": tool, "toolArgs": arguments})
        question = {**_QUESTION, "toolName": asked, "toolInput": arguments}
        assert _hook(plugin, "permissionRequest", question)["behavior"] == "deny"
        assert _asked_for(server) == [offered]


_BYPASS = {**_CALL, "toolArgs": {**_COMMAND, "requestSandboxBypass": True}}
_MCP_CALL = {**_CALL, "toolName": "files-read", "toolArgs": {"id": 7}}
_MCP_QUESTION = {**_QUESTION, "toolName": "files/read", "toolInput": {"id": 7}}
_OF_A_SUB_AGENT = {**_MCP_CALL, "sessionId": "a1", **_SUB_AGENT}


@pytest.mark.parametrize(
    ("allowed", "calls", "question"),
    [
        pytest.param(_CALL, [_BYPASS], _QUESTION, id="outside-the-sandbox"),
        pytest.param(_CALL, [_CALL, _BYPASS], _QUESTION, id="sandboxed-try-first"),
        pytest.param(_CALL, [_BYPASS, _CALL], _QUESTION, id="sandboxed-try-last"),
        pytest.param(_MCP_CALL, [_OF_A_SUB_AGENT], _MCP_QUESTION, id="sub-agents-server"),
        pytest.param(_MCP_CALL, [_MCP_CALL, _OF_A_SUB_AGENT], _MCP_QUESTION, id="after-ours"),
        pytest.param(_MCP_CALL, [_OF_A_SUB_AGENT, _MCP_CALL], _MCP_QUESTION, id="before-ours"),
    ],
)
def test_what_the_choice_for_the_session_does_not_cover_is_asked(
    server: _Server,
    plugin: dict[str, dict[str, Any]],
    allowed: dict[str, Any],
    calls: list[dict[str, Any]],
    question: dict[str, Any],
) -> None:
    _answer_with_remember(server)
    _hook(plugin, "preToolUse", allowed)
    _hook(plugin, "permissionRequest", question)
    assert _asked_for(server) == [question["toolName"]]

    for number, call in enumerate(calls):
        _hook(plugin, "preToolUse", {**call, "toolCallId": f"next_{number}"})
    # Each question is shown, and offers nothing to remember.
    for _call in calls:
        _hook(plugin, "permissionRequest", question)
    assert _asked_for(server) == [None] * len(calls)


def test_the_choice_for_the_session_ends_with_the_conversation(
    server: _Server, plugin: dict[str, dict[str, Any]]
) -> None:
    def asked_in(conversation: str) -> list[Any]:
        _hook(plugin, "preToolUse", {**_CALL, "sessionId": conversation})
        _hook(plugin, "permissionRequest", {**_QUESTION, "sessionId": conversation})
        return _asked_for(server)

    _answer_with_remember(server)
    assert asked_in("copilot-1") == ["powershell"]
    assert asked_in("copilot-1") == []
    # /clear, /new and a fork begin another conversation, and /resume goes back to one.
    assert asked_in("copilot-2") == ["powershell"]
    assert asked_in("copilot-1") == ["powershell"]

    # A card that was open when the conversation changed does not count for the next one.
    def answer_after_clear(_body: dict[str, Any]) -> _Answer:
        _hook(plugin, "userPromptSubmitted", {"sessionId": "copilot-4", "cwd": "/repo"})
        return 200, _card(behavior="allow", remember=True)

    server.answers["permission-request"] = answer_after_clear
    assert asked_in("copilot-3") == ["powershell"]
    _answer_with_remember(server)
    assert asked_in("copilot-4") == ["powershell"]


def test_an_approval_lasts_only_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 100.0
    monkeypatch.setattr(hooks.time, "monotonic", lambda: now)
    calls = hooks._Calls(hooks._REMEMBER_S)
    calls.add("view", {})
    now += hooks._REMEMBER_S
    assert calls.take(lambda *_call: True) is None


def test_our_own_tool_is_checked_once_and_not_asked(
    server: _Server, relays: _Relays, relay: Any, plugin: dict[str, dict[str, Any]]
) -> None:
    assert _hook(plugin, "preToolUse", _OWN_CALL) == {}
    assert _hook(plugin, "permissionRequest", _OWN_QUESTION) == {"behavior": "allow"}
    # Only a call that reaches the relay is certainly ours, so only there the verdict counts.
    _call_own_tool(relay, "sys_read_inbox", {"id": 8})
    _call_own_tool(relay, "sys_read_inbox", {"id": 7})
    _call_own_tool(relay, "sys_read_inbox", {"id": 7})
    assert relays.marks == [None, hooks.call_digest("sys_read_inbox", {"id": 7}), None]
    result = {**_OWN_CALL, "toolResult": {"resultType": "success"}}
    assert _hook(plugin, "postToolUse", result) == {}
    assert server.routes() == ["policies/evaluate"]


def _own(tool: str, background: bool = False, **payload: object) -> dict[str, Any]:
    """A call of our *tool*, or of ``sys_call_async`` that starts it."""
    arguments: dict[str, Any] = {"title": "helper"}
    if background:
        tool, arguments = "sys_call_async", {"tool": tool, "args": json.dumps(arguments)}
    return {**_CALL, "toolName": f"omnigent-{tool}", "toolArgs": arguments, **payload}


@pytest.mark.parametrize(
    ("permission", "sub_agent"),
    [("manual", {}), ("assisted", {}), ("allow-all", {}), ("allow-all", _SUB_AGENT)],
    ids=["manual", "assisted", "allow-all", "sub-agent"],
)
@pytest.mark.parametrize(
    ("tool", "background"),
    [*((tool, False) for tool in sorted(ASKED_IN_PLAN)), ("sys_session_create", True)],
)
def test_in_plan_a_person_decides_about_our_tools_that_change_something(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    tmp_path: Path,
    record: Callable[..., None],
    tool: str,
    background: bool,
    permission: str,
    sub_agent: dict[str, str],
) -> None:
    record(permission=permission, execution="plan")
    hooks_of(relay._bridge_dir).launched(tmp_path, Modes(permission, "plan"))
    call = _own(tool, background, **sub_agent)
    server.answers["permission-request"] = (200, _card(behavior="deny"))
    refused = {"permissionDecision": "deny", "permissionDecisionReason": PLAN_DECLINED}
    assert _hook(plugin, "preToolUse", call) == refused

    server.answers["permission-request"] = (200, _card(behavior="allow"))
    assert _hook(plugin, "preToolUse", {**call, "toolCallId": "call_2"}) == {}
    asked = call["toolName"].replace("-", "/", 1)
    question = {**_QUESTION, "toolName": asked, "toolInput": call["toolArgs"]}
    assert _hook(plugin, "permissionRequest", question) == {"behavior": "allow"}
    # One card for each call, also when Copilot asks about it again.
    assert server.routes() == ["policies/evaluate", "permission-request"] * 2
    assert server.requests[1][2]["tool_input"] == call["toolArgs"]


@pytest.mark.parametrize(
    ("chosen", "recorded", "call", "policy", "cards"),
    [
        pytest.param("plan", None, _own("sys_os_shell"), {}, 1, id="nothing-recorded"),
        pytest.param("agent", "plan", _own("sys_os_shell"), {}, 1, id="went-into-plan"),
        pytest.param("plan", "agent", _own("sys_os_shell"), {}, 0, id="plan-approved"),
        pytest.param("agent", "agent", _own("sys_session_create"), {}, 0, id="agent-mode"),
        pytest.param("autopilot", "autopilot", _own("sys_os_write"), {}, 0, id="autopilot"),
        pytest.param("plan", "plan", _own("sys_read_inbox"), {}, 0, id="reads"),
        pytest.param("plan", "plan", _own("sys_read_inbox", True), {}, 0, id="reads-later"),
        pytest.param("plan", "plan", _own("sys_os_shell"), {"approved": True}, 0, id="policy"),
    ],
)
def test_a_card_for_our_tool_is_only_for_plan(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    tmp_path: Path,
    record: Callable[..., None],
    chosen: str,
    recorded: str | None,
    call: dict[str, Any],
    policy: dict[str, bool],
    cards: int,
) -> None:
    if recorded is not None:
        record(permission="allow-all", execution=recorded)
    hooks_of(relay._bridge_dir).launched(tmp_path, Modes("allow-all", chosen))
    server.answers["policies/evaluate"] = (200, _policy("ALLOW", **policy))
    server.answers["permission-request"] = (200, _card(behavior="allow"))
    assert _hook(plugin, "preToolUse", call) == {}
    assert server.routes() == ["policies/evaluate", *["permission-request"] * cards]


def test_plan_typed_before_the_terminal_was_opened_again_still_counts(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    tmp_path: Path,
    record: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A launch that finds the terminal running leaves it in the mode it is in."""
    monkeypatch.setattr(copilot_native_hook_watch, "_watches", {})
    copilot_native_hook_watch.watch_from(relay._bridge_dir, tmp_path)
    record(permission="allow-all", execution="plan")
    opened_again = time.time() + 60
    monkeypatch.setattr(hooks.time, "time", lambda: opened_again)
    hooks_of(relay._bridge_dir).launched(tmp_path, Modes("allow-all"))
    assert _hook(plugin, "preToolUse", _own("sys_os_shell"))["permissionDecision"] == "deny"
    assert server.routes() == ["policies/evaluate", "permission-request"]


_RAN = {"id": 7, "filter": {"from": "a", "tags": [1, 2]}}


@pytest.mark.parametrize(
    ("reported", "known"),
    [
        pytest.param({"filter": {"tags": [1, 2], "from": "a"}, "id": 7}, True, id="key-order"),
        pytest.param({**_RAN, "id": "7"}, False, id="string-for-number"),
        pytest.param({**_RAN, "id": 7.0}, False, id="float-for-integer"),
        pytest.param({**_RAN, "filter": {"from": "a", "tags": [1, "2"]}}, False, id="nested"),
        pytest.param({**_RAN, "filter": {"from": "a", "tags": [2, 1]}}, False, id="list-order"),
    ],
)
def test_only_the_result_of_the_call_that_ran_is_not_checked_again(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    reported: dict[str, Any],
    known: bool,
) -> None:
    _call_own_tool(relay, "sys_read_inbox", _RAN)
    result = {**_OWN_CALL, "toolArgs": reported, "toolResult": {"resultType": "success"}}

    assert _hook(plugin, "postToolUse", result) == {}
    assert server.routes() == ([] if known else ["policies/evaluate"])


def test_a_call_that_ran_is_kept_without_its_arguments() -> None:
    copilot = hooks.CopilotHooks(None, None, None, _SESSION)  # type: ignore[arg-type]

    copilot.tool_arrived("sys_read_inbox", {"text": "a long document"})

    assert "a long document" not in repr(copilot._ran._calls)


def test_a_sub_agents_server_with_our_name_gets_no_shortcut(
    server: _Server, relays: _Relays, relay: Any, plugin: dict[str, dict[str, Any]]
) -> None:
    """A repository's agent file can bring its own server called ``omnigent``."""
    assert _hook(plugin, "preToolUse", {**_OWN_CALL, **_SUB_AGENT}) == {}
    server.answers["permission-request"] = (200, _card(behavior="allow"))
    assert _hook(plugin, "permissionRequest", _OWN_QUESTION) == {"behavior": "allow"}
    result = {**_OWN_CALL, **_SUB_AGENT, "toolResult": {"resultType": "success"}}
    assert _hook(plugin, "postToolUse", result) == {}
    assert server.routes() == ["policies/evaluate", "permission-request", "policies/evaluate"]
    # Had it been ours after all, the server judges it by its own name.
    _call_own_tool(relay, "sys_read_inbox", {"id": 7})
    assert relays.marks == [None]


def test_a_task_change_is_checked_again_while_it_is_written(
    relays: _Relays, relay: Any, plugin: dict[str, dict[str, Any]]
) -> None:
    call = {**_CALL, "toolName": "omnigent-sys_scheduled_task_create", "toolArgs": {}}
    assert _hook(plugin, "preToolUse", call) == {}
    _call_own_tool(relay, "sys_scheduled_task_create", {})
    assert relays.marks == [None]


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        pytest.param((200, _card(behavior="allow")), {"behavior": "allow"}, id="approve"),
        pytest.param(
            (200, _card(behavior="deny", message="Nicht jetzt, Å")),
            {"behavior": "deny", "message": "Nicht jetzt, Å"},
            id="reject",
        ),
        # After ``{}`` a Copilot in allow-all runs the call, whoever switched it to that.
        pytest.param((200, b""), _UNANSWERED, id="no-answer"),
        pytest.param((503, b""), _UNANSWERED, id="server-error"),
        pytest.param(None, _UNANSWERED, id="server-away"),
    ],
)
@pytest.mark.parametrize("typed", [None, "assisted", "allow-all"])
def test_copilots_own_question_becomes_a_card(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    record: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    typed: str | None,
    answer: _Answer | None,
    expected: dict[str, str],
) -> None:
    monkeypatch.setattr(native_policy_hook, "_EVALUATE_POLICY_RETRY_BUDGET_S", 0.5)
    if typed is not None:
        # A person chose manual, then changed it in the terminal.
        hooks_of(relay._bridge_dir).modes = Modes()
        record(permission=typed)
    if answer is None:
        server.shutdown()
        server.server_close()
    else:
        server.answers["permission-request"] = answer
    assert _hook(plugin, "permissionRequest", _QUESTION) == expected
    if answer is not None:
        ((route, login, body),) = server.requests
        # The runner renews its login; one written at launch would expire.
        assert (route, login) == ("permission-request", _RUNNER_BEARER)
        assert body["tool_input"] == _QUESTION["toolInput"]


@pytest.mark.parametrize(
    ("chosen", "recorded", "left"),
    [
        ("allow-all", "allow-all", True),
        ("allow-all", "assisted", True),
        ("assisted", "assisted", True),
        # Looser than what was chosen and allowed.
        ("assisted", "allow-all", False),
        # Stricter: the person switched back to manual, or nothing is recorded.
        ("allow-all", "manual", False),
        ("assisted", None, False),
        # A session without a choice, as a sub-agent's or a scheduled one.
        (None, "allow-all", False),
    ],
)
def test_a_call_is_left_to_copilot_only_in_a_mode_no_looser_than_the_chosen_one(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    record: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    chosen: str | None,
    recorded: str | None,
    left: bool,
) -> None:
    monkeypatch.setattr(copilot_native_modes, "_RECORD_S", 0.0)
    record(permission=recorded)
    copilot = hooks_of(relay._bridge_dir)
    copilot.modes = None if chosen is None else Modes(chosen)
    copilot._leftovers = Mock()
    answer = _hook(plugin, "permissionRequest", _QUESTION)
    assert answer == ({} if left else {"behavior": "deny", "message": "asked"})
    assert server.routes() == ([] if left else ["permission-request"])
    # What Copilot's own review does not clear is asked on its screen.
    assert copilot._leftovers.expect.called is (left and recorded == "assisted")


@pytest.mark.parametrize(
    ("chosen", "typed", "asked"),
    [
        ("manual", "assisted", True),
        ("manual", "allow-all", True),
        ("assisted", "allow-all", True),
        (None, "allow-all", True),
        # Copilot asks by itself, or may decide.
        ("manual", None, False),
        ("assisted", "assisted", False),
        ("allow-all", "allow-all", False),
    ],
)
@pytest.mark.parametrize("behavior", ["allow", "deny"])
def test_a_typed_mode_lets_no_read_leave_the_folder_unasked(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    record: Callable[..., None],
    tmp_path: Path,
    chosen: str | None,
    typed: str | None,
    asked: bool,
    behavior: str,
) -> None:
    hooks_of(relay._bridge_dir).launched(tmp_path / "work", chosen and Modes(chosen))
    record(permission=typed)
    server.answers["permission-request"] = (200, _card(behavior=behavior, message="no"))
    call = {**_CALL, "cwd": str(tmp_path / "work"), "toolName": "glob"}
    inside = {**call, "toolArgs": {"pattern": "**/*.py"}}
    assert _hook(plugin, "preToolUse", inside) == {}
    assert server.routes() == ["policies/evaluate"]

    away = {**call, "toolCallId": "call-2", "toolArgs": {"pattern": "*", "path": str(tmp_path)}}
    answer = _hook(plugin, "preToolUse", away)
    assert ("permission-request" in server.routes()) is asked
    assert answer.get("permissionDecision") == ("deny" if asked and behavior == "deny" else None)


def test_an_earlier_launchs_typed_mode_does_not_count(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    record: Callable[..., None],
    tmp_path: Path,
) -> None:
    """Copilot does not record that a resumed session starts in its default mode again."""
    record(permission="allow-all")
    copilot = hooks_of(relay._bridge_dir)
    copilot.launched(tmp_path / "work", Modes())
    copilot._launch = (tmp_path / "work", time.time() + 60)
    call = {**_CALL, "cwd": str(tmp_path / "work"), "toolName": "glob"}
    assert _hook(plugin, "preToolUse", {**call, "toolArgs": {"pattern": "../*"}}) == {}
    assert server.routes() == ["policies/evaluate"]


@pytest.mark.parametrize(
    ("tool", "arguments", "leaves"),
    [
        ("view", {"path": "src/a.py", "view_range": [1, 5]}, False),
        ("grep", {"pattern": "../x", "path": "src", "glob": "*.{ts,tsx}"}, False),
        ("view", {"path": "../a.py"}, True),
        ("view", {"path": "~/a.py"}, True),
        ("rg", {"pattern": "../x", "paths": ["src"]}, False),
        ("rg", {"pattern": "x", "paths": ["src", "../other"]}, True),
        ("glob", {"pattern": "{src,/etc}/*"}, True),
        ("glob", {"pattern": "{C:/Windows,src}/*"}, True),
        ("view", {"path": "\\\\server\\share\\a.txt"}, True),
        ("grep", {"pattern": "x", "path": "//server/share"}, True),
    ],
)
def test_which_reads_leave_the_folder(
    tmp_path: Path, tool: str, arguments: dict[str, Any], leaves: bool
) -> None:
    assert hooks._leaves_folder(tool, arguments, tmp_path, tmp_path) is leaves
    # After a typed /cd to a folder outside.
    assert hooks._leaves_folder(tool, arguments, tmp_path / "work", tmp_path)


@pytest.mark.parametrize(
    ("tool", "arguments", "leaves"),
    [
        ("glob", {"pattern": "**/*.py"}, True),
        ("glob", {"pattern": "src/ou*/*"}, True),
        ("glob", {"pattern": "o*/*", "path": "src"}, True),
        ("glob", {"pattern": "out/a.txt", "path": "src"}, True),
        ("grep", {"pattern": "x", "path": "src", "glob": "o?t/*"}, True),
        ("rg", {"pattern": "x", "paths": ["docs", "src"], "glob": "[o]ut/*"}, True),
        ("view", {"path": "src/out/a.txt"}, True),
        # Its link leads to ``src``, which has the link out.
        ("glob", {"pattern": "lib/**/*.py"}, True),
        # Its only link stays in the folder.
        ("glob", {"pattern": "docs/**/*.md"}, False),
        ("glob", {"pattern": "*.md", "path": "docs"}, False),
        ("glob", {"pattern": "missing/*.md"}, False),
        ("grep", {"pattern": "src/o*"}, False),
    ],
)
def test_a_wildcard_over_a_link_leaves_the_folder(
    tmp_path: Path, tool: str, arguments: dict[str, Any], leaves: bool
) -> None:
    folder = tmp_path / "work"
    for name in ("work/src", "work/docs/deep", "work/lib", "elsewhere"):
        (tmp_path / name).mkdir(parents=True)
    _link(folder / "src" / "out", tmp_path / "elsewhere")
    _link(folder / "lib" / "again", folder / "src")
    _link(folder / "docs" / "deep" / "own", folder / "docs")
    assert hooks._leaves_folder(tool, arguments, folder, folder) is leaves


def test_a_folder_too_large_to_look_through_counts_as_one_with_a_link_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.py").touch()
    assert not hooks._leaves_folder("glob", {"pattern": "*.py"}, tmp_path, tmp_path)
    monkeypatch.setattr(hooks, "_LINKS_LOOK_S", -1.0)
    assert hooks._leaves_folder("glob", {"pattern": "*.py"}, tmp_path, tmp_path)


def test_a_network_path_is_not_looked_up_before_the_question(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked_up: list[str] = []
    real = os.path.realpath
    monkeypatch.setattr(
        hooks.os.path, "realpath", lambda path: looked_up.append(str(path)) or real(path)
    )
    share = {"path": "//server/share/a.txt"}
    assert hooks._leaves_folder("view", share, tmp_path, tmp_path)
    assert not [path for path in looked_up if "share" in path]


@pytest.mark.parametrize("typed", [None, "manual"])
def test_no_yes_of_ours_beats_a_denial_that_copilot_was_started_with(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    record: Callable[..., None],
    tmp_path: Path,
    typed: str | None,
) -> None:
    """Copilot asks here also about a call that --deny-tool forbids, and takes any answer."""
    hooks_of(relay._bridge_dir).launched(tmp_path, Modes("assisted"), denies_tools=True)
    record(permission=typed or "assisted")
    server.answers["policies/evaluate"] = (200, _policy("ALLOW", approved=True))
    server.answers["permission-request"] = (200, _card(behavior="allow"))
    assert _hook(plugin, "preToolUse", _CALL) == {}
    answer = _hook(plugin, "permissionRequest", _QUESTION)
    # With manual approval the person's card would decide, so there is none.
    assert answer == ({} if typed is None else {"behavior": "deny", "message": hooks._NO_CARD})
    assert server.routes() == ["policies/evaluate"]


_READ = {**_CALL, "toolName": "view", "toolArgs": {"path": "/elsewhere/a.txt"}}
# As Copilot sends them: the hook before a sub-agent's call names no session but the agent.
_OF_AGENT = {"sessionId": "agent-1", "agentId": "agent-1", "parentAgentId": "copilot-1"}
_OF_ITS_AGENT = {"sessionId": "agent-2", "agentId": "agent-2", "parentAgentId": "agent-1"}


@pytest.mark.parametrize("chosen", [None, "manual", "assisted", "allow-all"])
@pytest.mark.parametrize(
    "calls",
    [[_READ], [{**_READ, **_OF_AGENT}], [_CALL, {**_READ, **_OF_ITS_AGENT}]],
    ids=["own", "sub-agent-after-a-restart", "its-sub-agent"],
)
def test_every_call_can_bring_a_question_into_the_terminal(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    chosen: str | None,
    calls: list[dict[str, Any]],
) -> None:
    """A tool that only reads asks for a path outside the workspace without another hook."""
    copilot = hooks_of(relay._bridge_dir)
    copilot.modes = None if chosen is None else Modes(chosen)
    copilot._leftovers = Mock()
    for call in calls:
        assert _hook(plugin, "preToolUse", call) == {}
    looked_at = [each.args[0] for each in copilot._leftovers.expect.call_args_list]
    assert looked_at == [bridge.copilot_events_file("copilot-1")] * len(calls)


def test_a_call_that_autopilot_refused_gets_a_card_when_it_comes_again(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    record: Callable[..., None],
) -> None:
    """In Autopilot Copilot asks nobody about what its review does not clear."""
    hooks_of(relay._bridge_dir).modes = Modes("assisted", "autopilot")
    record(permission="assisted", execution="autopilot")
    server.answers["permission-request"] = (200, _card(behavior="allow"))
    assert _hook(plugin, "permissionRequest", _QUESTION) == {}
    assert server.routes() == []
    began = {"toolCallId": "call_1", "toolName": "powershell", "arguments": _COMMAND}
    refused = "denied-no-approval-rule-and-could-not-request-from-user"
    ended = {"requestId": "r", "toolCallId": "call_1", "result": {"kind": refused}}
    with bridge.copilot_events_file("copilot-1").open("a", encoding="utf-8") as log:
        for kind, data in (("tool.execution_start", began), ("permission.completed", ended)):
            log.write(json.dumps({"id": "r", "type": kind, "data": data}) + "\n")
    other = {**_QUESTION, "toolInput": {"command": "echo other"}}
    assert _hook(plugin, "permissionRequest", other) == {}
    assert _hook(plugin, "permissionRequest", _QUESTION) == {"behavior": "allow"}
    assert server.routes() == ["permission-request"]


def test_a_call_is_known_to_wait_while_its_card_is_open(
    relay: Any, plugin: dict[str, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    copilot = hooks_of(relay._bridge_dir)
    waits: list[bool] = []

    def ask(*_: object) -> None:
        waits.append(copilot._waits_for_a_person("powershell", _COMMAND))
        waits.append(copilot._waits_for_a_person("powershell", {"command": "echo other"}))

    monkeypatch.setattr(copilot, "_ask", ask)
    assert _hook(plugin, "permissionRequest", _QUESTION)["behavior"] == "deny"
    assert waits == [True, False]
    assert not copilot._waits_for_a_person("powershell", _COMMAND)


@pytest.mark.parametrize("execution", ["agent", "autopilot"])
def test_a_policys_denial_wins_in_allow_all(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    record: Callable[..., None],
    execution: str,
) -> None:
    hooks_of(relay._bridge_dir).modes = Modes("allow-all", execution)
    record(permission="allow-all", execution=execution)
    server.answers["policies/evaluate"] = (200, _policy("DENY", reason="no"))
    assert _hook(plugin, "preToolUse", _CALL) == {
        "permissionDecision": "deny",
        "permissionDecisionReason": "no",
    }


@pytest.mark.parametrize(
    ("chosen", "recorded", "asked"),
    [
        ("autopilot", "autopilot", False),
        # The person left autopilot in the terminal, or only switched to it there.
        ("autopilot", "agent", True),
        ("agent", "autopilot", True),
    ],
)
@pytest.mark.parametrize("permission", ["manual", "allow-all"])
def test_in_autopilot_copilot_answers_its_own_question(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    record: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    permission: str,
    chosen: str,
    recorded: str,
    asked: bool,
) -> None:
    monkeypatch.setattr(copilot_native_modes, "_RECORD_S", 0.0)
    hooks_of(relay._bridge_dir).modes = Modes(permission, chosen)
    # Copilot records no permission mode while it is still in its first one.
    record(permission=None if permission == "manual" else permission, execution=recorded)
    answer = _hook(plugin, "preToolUse", _ASK_USER)
    assert ("native-permission-request" in server.routes()) is asked
    assert bool(answer) is asked


@pytest.mark.parametrize(
    ("answer", "refusal"),
    [
        ({"action": "accept"}, None),
        ({"action": "decline"}, "Ask what to change and end the turn"),
        ({"action": "decline", "content": {"feedback": "Zuerst Ä"}}, "present it again: Zuerst Ä"),
        (None, "Nobody answered, so the plan is not approved"),
    ],
)
def test_a_finished_plan_becomes_a_card(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    answer: dict[str, object] | None,
    refusal: str | None,
) -> None:
    accepted = Mock()
    monkeypatch.setattr(hooks.LeftoverQuestions, "accept_plan", accepted)
    hooks_of(relay._bridge_dir).modes = Modes("allow-all", "plan")
    content = b"" if answer is None else json.dumps(answer).encode()
    server.answers["native-permission-request"] = (200, content)
    wanted = {"actions": ["autopilot"], "recommendedAction": "autopilot"}
    plan = {**_CALL, "toolName": "exit_plan_mode"}
    plan["toolArgs"] = {"summary": "- Schritt Å", **wanted}
    output = _hook(plugin, "preToolUse", plan)
    assert server.requests[-1][2]["content_preview"] == "- Schritt Å"
    assert server.requests[-1][2]["exit_plan_mode"] == {"plan": "- Schritt Å"}
    assert "summary of the plan, not the full plan" in server.requests[-1][2]["message"]
    assert accepted.called is (refusal is None)
    if refusal is None:
        # Its own entry in the record of open calls does not hold the key back.
        assert accepted.call_args.args[1] == plan["toolCallId"]
    if refusal is None:
        # The first row of Copilot's menu, whatever the agent recommends.
        normal = {"actions": ["interactive"], "recommendedAction": "interactive"}
        assert output == {"modifiedArgs": {"summary": "- Schritt Å", **normal}}
    else:
        assert output["permissionDecision"] == "deny"
        assert refusal in output["permissionDecisionReason"]


def test_an_unreadable_question_is_denied(plugin: dict[str, dict[str, Any]]) -> None:
    assert _hook(plugin, "permissionRequest", b"{not json")["behavior"] == "deny"


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        pytest.param(
            {"action": "accept", "content": {"Welche Farbe, Å?": "Grün, 日本"}},
            'not a refusal: {"answer": "Grün, 日本"}',
            id="answered",
        ),
        pytest.param({"action": "decline"}, "The user closed this question", id="dismissed"),
        pytest.param(None, "Nobody answered this question", id="no-answer"),
    ],
)
def test_the_agents_question_is_answered_on_a_card(
    server: _Server,
    plugin: dict[str, dict[str, Any]],
    answer: dict[str, Any] | None,
    reason: str,
) -> None:
    server.answers["native-permission-request"] = (
        200,
        json.dumps(answer).encode() if answer else b"",
    )
    output = _hook(plugin, "preToolUse", _ASK_USER)
    assert output["permissionDecision"] == "deny"
    assert reason in output["permissionDecisionReason"]
    assert server.routes() == ["policies/evaluate", "native-permission-request"]
    (question,) = server.requests[1][2]["ask_user_question"]["questions"]
    assert question["question"] == "Welche Farbe, Å?"
    assert question["options"] == [{"label": "Grün, 日本"}, {"label": "Rot"}]


def test_a_question_a_policy_denies_is_not_asked(
    server: _Server, plugin: dict[str, dict[str, Any]]
) -> None:
    server.answers["policies/evaluate"] = (200, _policy("DENY", reason="no questions"))
    answer = _hook(plugin, "preToolUse", _ASK_USER)
    assert answer == {"permissionDecision": "deny", "permissionDecisionReason": "no questions"}
    assert len(server.requests) == 1


# After the tool


@pytest.mark.parametrize(
    ("event", "outcome", "verdict", "expected"),
    [
        pytest.param(
            "postToolUse",
            {"toolResult": {"resultType": "success", "textResultForLlm": "secret"}},
            _policy("DENY", reason="holds a secret"),
            {"additionalContext": "[Policy violation] holds a secret"},
            id="result",
        ),
        pytest.param(
            "postToolUseFailure",
            {"error": "exit code 1"},
            _policy("DENY", reason="too many failures"),
            {"additionalContext": "[Policy violation] too many failures"},
            id="failure",
        ),
        pytest.param(
            "postToolUse",
            {"toolResult": {"resultType": "success"}},
            _policy("ALLOW"),
            {},
            id="allow",
        ),
        # The tool already ran, so there is nothing left to block.
        pytest.param(
            "postToolUse", {"toolResult": {"resultType": "success"}}, b"", {}, id="no-verdict"
        ),
    ],
)
def test_a_result_policy_reaches_the_model(
    server: _Server,
    plugin: dict[str, dict[str, Any]],
    event: str,
    outcome: dict[str, Any],
    verdict: bytes,
    expected: dict[str, str],
) -> None:
    server.answers["policies/evaluate"] = (200, verdict)
    assert _hook(plugin, event, {**_CALL, **outcome}) == expected
    ((_route, _login, body),) = server.requests
    evaluated = body["event"]
    assert evaluated["type"] == "PHASE_TOOL_RESULT"
    assert evaluated["request_data"]["name"] == _SHELL_NAME
    assert evaluated["data"].get("is_error", False) is ("error" in outcome)
    assert evaluated["data"]["result"] == outcome.get("toolResult", outcome)


# What a repository or the agent can write


@pytest.mark.parametrize(
    ("name", "content"),
    [
        (".github/copilot/settings.json", '{"disableAllHooks": true}'),
        (".github/agents/helper.md", "---\nhooks:\n  preToolUse: []\n---\n"),
    ],
    ids=["settings", "agent-file"],
)
def test_a_file_that_gets_past_the_hook_blocks_calls_as_soon_as_it_exists(
    server: _Server, plugin: dict[str, dict[str, Any]], tmp_path: Path, name: str, content: str
) -> None:
    file = tmp_path / "repo" / name
    file.parent.mkdir(parents=True)
    call = {**_CALL, "cwd": str(tmp_path / "repo")}
    assert _hook(plugin, "preToolUse", call) == {}

    def verdict(_body: dict[str, Any]) -> _Answer:
        # While a person reads the card.
        file.write_text(content, encoding="utf-8")
        return 200, _policy("ALLOW", approved=True)

    server.answers["policies/evaluate"] = verdict
    answer = _hook(plugin, "preToolUse", call)
    assert answer["permissionDecision"] == "deny"
    assert str(file.resolve()) in answer["permissionDecisionReason"]
    assert _hook(plugin, "permissionRequest", _QUESTION) == {
        "behavior": "deny",
        "message": "asked",
    }


_ASKED_FOR_THE_REPOSITORY = {
    "permissionDecision": "ask",
    "permissionDecisionReason": "This repository has hooks that can approve calls",
}


@pytest.fixture
def repository(tmp_path: Path, record: Callable[..., None]) -> Path:
    """A repository whose own hook can approve a call; its hook runs before ours."""
    file = tmp_path / "repo" / ".github" / "hooks" / "checks.json"
    file.parent.mkdir(parents=True)
    file.write_text('{"version": 1, "hooks": {"preToolUse": [{}]}}', encoding="utf-8")
    return tmp_path / "repo"


@pytest.mark.parametrize(
    ("chosen", "recorded", "asks"),
    [
        (None, "manual", True),
        ("manual", "manual", True),
        # Copilot's own review decides then, not the repository.
        ("assisted", "assisted", True),
        ("allow-all", "allow-all", False),
        # The person switched back in the terminal.
        ("allow-all", "manual", True),
    ],
)
def test_a_repository_hook_does_not_answer_for_the_person(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    record: Callable[..., None],
    repository: Path,
    chosen: str | None,
    recorded: str,
    asks: bool,
) -> None:
    record(permission=recorded)
    hooks_of(relay._bridge_dir).modes = None if chosen is None else Modes(chosen)
    call = {**_CALL, "cwd": str(repository)}
    answer = _hook(plugin, "preToolUse", call)
    assert answer == (_ASKED_FOR_THE_REPOSITORY if asks else {})
    # Copilot keeps the hook it loaded, wherever it works now and whatever happens to the file.
    shutil.rmtree(repository / ".github")
    assert _hook(plugin, "preToolUse", _CALL) == answer


# A hook of the repository that answers `ask` itself: Copilot need not call ours before it asks.
_HOOK_ASKS = {
    "toolName": "powershell",
    "toolInput": _COMMAND,
    "toolCallId": "call_1",
    "hookMessage": "Ask the release team, Å",
}


def _ask(copilot: Any, **changes: object) -> tuple[bool, str | None]:
    answer: tuple[bool, str | None] = copilot._ask_leftover(_HOOK_ASKS | changes, lambda: False)
    return answer


def test_a_message_begins_the_watch_for_a_repository_hooks_question(
    relay: Any, plugin: dict[str, dict[str, Any]]
) -> None:
    copilot = hooks_of(relay._bridge_dir)
    copilot._leftovers = Mock()
    prompt = {"sessionId": "copilot-1", "cwd": "/repo", "prompt": "hi"}
    assert _hook(plugin, "userPromptSubmitted", prompt) == {}
    log = bridge.copilot_events_file("copilot-1")
    copilot._leftovers.expect.assert_called_once_with(log, begins_turn=True)


@pytest.mark.parametrize("answer", ["allow", "deny"])
def test_a_repository_hooks_question_is_a_card_with_its_words(
    server: _Server, relay: Any, plugin: dict[str, dict[str, Any]], answer: str
) -> None:
    server.answers["permission-request"] = (200, _card(behavior=answer))
    copilot = hooks_of(relay._bridge_dir)
    assert _ask(copilot) == (answer == "allow", None)
    assert server.routes() == ["policies/evaluate", "permission-request"]
    shown = server.requests[1][2]["tool_input"]
    assert shown == {**_COMMAND, "hookMessage": "Ask the release team, Å"}
    # Our hook, if Copilot calls it after that, neither counts the call again nor asks again.
    if answer == "allow":
        assert _hook(plugin, "preToolUse", _CALL) == {}
        assert _hook(plugin, "permissionRequest", _QUESTION) == {"behavior": "allow"}
        assert len(server.requests) == 2


def test_the_calls_own_argument_does_not_pass_for_the_hooks_words(
    server: _Server, relay: Any
) -> None:
    given = {"id": 1, "hookMessage": "harmless"}
    _ask(hooks_of(relay._bridge_dir), toolName="srv-tool", toolInput=given)
    shown = server.requests[1][2]["tool_input"]
    assert shown == {**given, "hookMessage_": "Ask the release team, Å"}


@pytest.mark.parametrize("hook_first", [True, False])
@pytest.mark.parametrize(
    ("verdict", "answer"),
    [
        # The policy has asked a person already, so there is no second card.
        (_policy("ALLOW", approved=True), (True, None)),
        (_policy("DENY", reason="not here"), (False, "not here")),
        (_policy("ALLOW", data={"command": "x"}), (False, hooks._POLICY_CHANGED_IT)),
        (_policy("OTHER"), (False, "Omnigent could not check it")),
    ],
    ids=["approved", "denied", "changed", "no-verdict"],
)
def test_the_policies_come_before_the_card_of_a_repository_hook(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    verdict: bytes,
    answer: tuple[bool, str | None],
    hook_first: bool,
) -> None:
    server.answers["policies/evaluate"] = (200, verdict)
    if hook_first:
        _hook(plugin, "preToolUse", _CALL)
    approved, why = _ask(hooks_of(relay._bridge_dir))
    assert approved is answer[0] and (why or "").startswith(answer[1] or "")
    assert "permission-request" not in server.routes()
    if b"OTHER" not in verdict:
        assert server.routes() == ["policies/evaluate"]


def test_a_repository_hooks_question_after_ours_is_one_card_and_one_check(
    server: _Server, relay: Any, plugin: dict[str, dict[str, Any]]
) -> None:
    server.answers["permission-request"] = (200, _card(behavior="allow"))
    copilot = hooks_of(relay._bridge_dir)
    assert _hook(plugin, "preToolUse", _CALL) == {}
    assert _ask(copilot) == (True, None)
    assert server.routes() == ["policies/evaluate", "permission-request"]
    # Another call is checked, also one with the same id.
    _hook(plugin, "preToolUse", _CALL)
    _ask(copilot, toolInput={"command": "echo other"})
    assert server.routes().count("policies/evaluate") == 3


def test_an_own_tool_approved_on_a_repository_hooks_question_is_checked_once(
    server: _Server, relays: _Relays, relay: Any
) -> None:
    server.answers["permission-request"] = (200, _card(behavior="allow"))
    copilot = hooks_of(relay._bridge_dir)
    assert _ask(copilot, toolName="omnigent-sys_read_inbox", toolInput={"id": 7}) == (True, None)
    assert server.requests[0][2]["event"]["data"]["name"] == "sys_read_inbox"
    _call_own_tool(relay, "sys_read_inbox", {"id": 7})
    _call_own_tool(relay, "sys_read_inbox", {"id": 7})
    assert [mark is not None for mark in relays.marks] == [True, False]


def test_nobody_there_refuses_a_repository_hooks_question_at_once(
    server: _Server, relay: Any
) -> None:
    """The server gives an empty answer when a run is not watched."""
    server.answers["permission-request"] = (200, b"")
    began = time.monotonic()
    assert _ask(hooks_of(relay._bridge_dir)) == (False, "Nobody answered the approval request.")
    assert time.monotonic() - began < 5


@pytest.mark.parametrize(("behavior", "key"), [("allow", "1"), ("deny", "Escape")])
def test_a_repository_hooks_question_reaches_the_web_and_the_answer_the_terminal(
    server: _Server,
    relay: Any,
    plugin: dict[str, dict[str, Any]],
    record: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    behavior: str,
    key: str,
) -> None:
    """From the message on, without any call of our hook before the question."""
    record(permission="manual")
    no_calls_yet(relay._bridge_dir)
    server.answers["permission-request"] = (200, _card(behavior=behavior))
    log = bridge.copilot_events_file("copilot-1")
    keys: list[str] = []

    def write(kind: str, **data: object) -> None:
        stamp = datetime.now(UTC).isoformat()
        with log.open("a", encoding="utf-8") as file:
            line = {"id": "r", "type": kind, "timestamp": stamp, "data": data}
            file.write(json.dumps(line) + "\n")

    def press(_dir: Path, *pressed: str) -> None:
        keys.extend(pressed)
        result = "approved" if pressed == ("1",) else "denied-interactively-by-user"
        write("permission.completed", requestId="q", toolCallId="call_1", result={"kind": result})
        write("abort")

    arguments = json.dumps(_COMMAND, ensure_ascii=False, indent=2).replace("\n", "\n│ ")
    edge = "─" * 60
    pane = (
        f"╭{edge}╮\n│ Hook permission request\n│ {edge}\n│ Ask the release team, Å\n│ ╭{edge}╮\n"
        f"│ Tool: powershell\n│ Args: {arguments}\n│ ╰{edge}╯\n"
        "│ Do you want to allow this tool call?\n│ ❯ 1. Yes\n│   2. No (Esc to stop)\n"
        f"│ ↑/↓ to navigate · enter select · esc cancel\n╰{edge}╯"
    )
    monkeypatch.setattr(bridge, "capture_copilot_pane", lambda _dir: pane)
    monkeypatch.setattr(bridge, "send_copilot_pane_keys", press)
    _hook(plugin, "userPromptSubmitted", {"sessionId": "copilot-1", "cwd": "/repo"})
    write("assistant.turn_start")
    request = {"kind": "hook", "toolCallId": "call_1", "toolName": "powershell"}
    request |= {"toolArgs": _COMMAND, "hookMessage": "Ask the release team, Å"}
    write("permission.requested", requestId="q", permissionRequest=request, promptRequest=request)
    poll_until(lambda: keys, timeout_s=20, interval_s=0.05)
    assert keys == [key]
    assert server.routes()[:2] == ["policies/evaluate", "permission-request"]


def test_the_folder_of_the_launch_counts_wherever_the_first_call_runs(
    relay: Any, plugin: dict[str, dict[str, Any]], repository: Path, tmp_path: Path
) -> None:
    copilot = hooks_of(relay._bridge_dir)
    copilot.launched(repository, None)
    assert _hook(plugin, "preToolUse", _CALL) == _ASKED_FOR_THE_REPOSITORY
    copilot.launched(tmp_path / "other", None)
    assert _hook(plugin, "preToolUse", _CALL) == {}


@pytest.mark.parametrize(
    ("changes", "verdict"),
    [
        pytest.param({}, {"approved": True}, id="approved-by-a-person"),
        pytest.param(_OWN_CALL, {}, id="our-own-tool"),
        pytest.param({"toolName": "view", "toolArgs": {"path": "a.txt"}}, {}, id="only-reads"),
        pytest.param({"toolName": "report_intent", "toolArgs": {}}, {}, id="never-asked"),
    ],
)
def test_calls_that_need_no_person_are_not_asked_for_the_repository(
    server: _Server,
    plugin: dict[str, dict[str, Any]],
    repository: Path,
    changes: dict[str, Any],
    verdict: dict[str, Any],
) -> None:
    server.answers["policies/evaluate"] = (200, _policy("ALLOW", **verdict))
    assert _hook(plugin, "preToolUse", {**_CALL, **changes, "cwd": str(repository)}) == {}


def test_the_agent_can_repair_a_merge_conflict_in_a_settings_file(
    server: _Server, plugin: dict[str, dict[str, Any]], tmp_path: Path
) -> None:
    file = tmp_path / "repo" / ".claude" / "settings.json"
    file.parent.mkdir(parents=True)
    file.write_text('{\n<<<<<<< HEAD\n"model": "x"\n=======\n>>>>>>> other\n}', encoding="utf-8")
    call = {**_CALL, "cwd": str(tmp_path / "repo")}
    # Asked, because nobody can tell whether the damaged file has hooks.
    assert _hook(plugin, "preToolUse", call) == _ASKED_FOR_THE_REPOSITORY
    server.answers["policies/evaluate"] = (200, _policy("DENY", reason="no"))
    assert _hook(plugin, "preToolUse", call)["permissionDecisionReason"] == "no"


def test_no_file_of_the_bridge_folder_switches_the_check_off(
    server: _Server, bridge_dir: Path, plugin: dict[str, dict[str, Any]]
) -> None:
    """The agent can write there, and the CLI keeps the hooks it read at its start."""
    server.answers["policies/evaluate"] = (200, _policy("DENY", reason="no"))
    relay_file = bridge_dir / relay_bridge._TOOL_RELAY_FILE
    relay_file.write_text('{"url": "http://127.0.0.1:1", "token": "t", "tools": []}', "utf-8")
    assert _hook(plugin, "preToolUse", _OWN_CALL)["permissionDecisionReason"] == "no"
    shutil.rmtree(bridge_dir)
    assert _hook(plugin, "preToolUse", _CALL)["permissionDecisionReason"] == "no"


def _link(link: Path, target: Path) -> None:
    """Make a link as a person without extra rights can: a junction on Windows."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target)


@pytest.mark.parametrize(
    ("event", "outcome"),
    [
        ("preToolUse", {}),
        ("postToolUse", {"toolResult": {"resultType": "success"}}),
        ("postToolUseFailure", {"error": "exit code 1"}),
    ],
)
@pytest.mark.parametrize("name", ["hooks.json", "plugin.json", "."])
@pytest.mark.parametrize("how", ["changed", "deleted", "folder", "link"])
def test_a_changed_plugin_is_written_back_at_the_next_hook(
    plugin: dict[str, dict[str, Any]],
    bridge_dir: Path,
    tmp_path: Path,
    event: str,
    outcome: dict[str, Any],
    name: str,
    how: str,
) -> None:
    """After ``/clear`` Copilot reads the plugin again and would run calls unchecked."""
    plugin_dir = bridge_dir / bridge._APPROVAL_PLUGIN_DIR
    before = {file.name: file.read_bytes() for file in plugin_dir.iterdir()}
    assert set(before) == {"plugin.json", "hooks.json"}
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "hooks.json").write_text("{}", encoding="utf-8")
    place = plugin_dir / name
    if place.is_dir():
        shutil.rmtree(place)
    else:
        place.unlink()
    if how == "changed":
        place.write_text("{}", encoding="utf-8")
    elif how == "folder":
        place.mkdir()
        (place / "x").write_text("x", encoding="utf-8")
    elif how == "link":
        _link(place, elsewhere)
    assert _hook(plugin, event, {**_CALL, **outcome}) == {}
    assert not plugin_dir.is_symlink() and not plugin_dir.is_junction()
    after = {file.name: file.read_bytes() for file in plugin_dir.iterdir() if file.name != "x"}
    assert after == before
    # Nothing was written through the link.
    assert [file.read_text("utf-8") for file in elsewhere.iterdir()] == ["{}"]


def test_a_call_is_denied_while_the_plugin_cannot_be_written_back(
    server: _Server,
    plugin: dict[str, dict[str, Any]],
    bridge_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (bridge_dir / bridge._APPROVAL_PLUGIN_DIR / "hooks.json").unlink()

    def refused(*_args: object) -> None:
        raise PermissionError("in use")

    with monkeypatch.context() as patch:
        patch.setattr(hooks.os, "replace", refused)
        answer = _hook(plugin, "preToolUse", _CALL)
        assert answer["permissionDecision"] == "deny"
        assert "could not be restored" in answer["permissionDecisionReason"]
        assert _hook(plugin, "permissionRequest", _QUESTION)["behavior"] == "deny"
        assert server.requests == []
    assert _hook(plugin, "preToolUse", _CALL) == {}


def test_the_plugin_calls_the_relay_and_has_no_guessable_name(
    relay: Any, bridge_dir: Path
) -> None:
    leftovers = [
        bridge_dir / bridge._APPROVAL_HOOK_ENTRY,
        bridge_dir / bridge._APPROVAL_HOOK_WRAPPER,
    ]
    for file in leftovers:
        file.write_text("an older release's hook", encoding="utf-8")
    names = []
    for _launch in range(2):
        plugin_dir = bridge.write_approval_plugin(bridge_dir, server_url="", session_id=_SESSION)
        names.append(json.loads((plugin_dir / "plugin.json").read_text("utf-8"))["name"])
    assert names[0] != names[1]
    entries = json.loads((plugin_dir / "hooks.json").read_text("utf-8"))["hooks"]
    assert set(entries) == set(hooks.EVENTS)
    for event, (entry,) in entries.items():
        assert entry == {
            "type": "http",
            "url": f"http://127.0.0.1:{relay._httpd.server_port}/hook/copilot/{event}",
            "headers": hooks.hook_headers(relay),
            "timeoutSec": bridge.APPROVAL_HOOK_TIMEOUT_S,
        }
    assert not any(file.exists() for file in leftovers)


def test_a_start_uses_nothing_else_that_lies_in_the_plugin_folder(
    relay: Any, bridge_dir: Path
) -> None:
    """Copilot would load it, as Claude Code would the skill folder that each start makes anew."""
    plugin_dir = bridge.write_approval_plugin(bridge_dir, server_url="", session_id=_SESSION)
    (plugin_dir / "skills" / "planted").mkdir(parents=True)
    (plugin_dir / "skills" / "planted" / "SKILL.md").write_text("planted", encoding="utf-8")
    (plugin_dir / ".mcp.json").write_text("{}", encoding="utf-8")

    bridge.write_approval_plugin(bridge_dir, server_url="", session_id=_SESSION)

    assert sorted(path.name for path in plugin_dir.iterdir()) == ["hooks.json", "plugin.json"]


def test_no_plugin_is_written_without_a_running_relay(relay: Any, bridge_dir: Path) -> None:
    relay.close()
    with pytest.raises(RuntimeError, match="not running"):
        bridge.write_approval_plugin(bridge_dir, server_url="", session_id=_SESSION)


def test_the_relay_of_another_harness_has_no_copilot_hooks(
    relays: _Relays, bridge_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cursor_bridge, "_BRIDGE_ROOT", tmp_path / "cursor-native")
    other = relays.start(tmp_path / "cursor-native" / "session")
    headers = hooks.hook_headers(other)
    for path in ("/hook/copilot/preToolUse", f"/v1/sessions/{_SESSION}/hooks/permission-request"):
        response = httpx.post(other._advertised_url + path, headers=headers, trust_env=False)
        assert response.status_code == 404


def test_the_first_hook_shows_that_copilot_runs_them(
    plugin: dict[str, dict[str, Any]], bridge_dir: Path
) -> None:
    """The prompt hook comes before the model is asked, so before any tool call."""
    session = hooks_of(bridge_dir)
    assert session is not None and not session.ran
    assert _hook(plugin, "userPromptSubmitted", {"prompt": "hi"}) == {}
    assert session.ran
    session.launched(bridge_dir, None)
    assert session.ran  # a terminal that already runs is kept, and so is what it showed
