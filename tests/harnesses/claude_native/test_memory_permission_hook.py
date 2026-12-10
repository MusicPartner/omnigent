"""Fork-owned tests: the Windows argv form of the managed-memory permission hook."""

from __future__ import annotations

import io
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from omnigent.harnesses.claude_native import memory_permission_hook

_PAYLOAD = {
    "hook_event_name": "PreToolUse",
    "permission_mode": "dontAsk",
    "tool_name": "mcp__omnigent__memory_search",
}
_ALLOW = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow"}}


class _Relay(BaseHTTPRequestHandler):
    status = 200
    requests: list[tuple[str, str | None, bytes]] = []

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        type(self).requests.append((self.path, self.headers.get("Authorization"), body))
        answer = json.dumps(_ALLOW).encode("utf-8")
        self.send_response(type(self).status)
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def log_message(self, format: str, *args: object) -> None:
        del format, args


@pytest.fixture
def relay_bridge_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A bridge dir whose ``tool_relay.json`` names a local relay that records requests."""
    monkeypatch.setattr(_Relay, "requests", [])
    monkeypatch.setattr(_Relay, "status", 200)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Relay)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (tmp_path / "tool_relay.json").write_text(
        json.dumps({"url": f"http://127.0.0.1:{server.server_port}/", "token": "relay-token"}),
        encoding="utf-8",
    )
    try:
        yield tmp_path
    finally:
        server.shutdown()
        server.server_close()


def _run(bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, payload: bytes) -> int:
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(payload), encoding="utf-8"))
    return memory_permission_hook.main(["--bridge-dir", str(bridge_dir)])


def test_hook_prints_the_relay_answer(
    relay_bridge_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsysbinary: pytest.CaptureFixture[bytes],
) -> None:
    payload = json.dumps(_PAYLOAD).encode("utf-8")
    # A configured proxy must not receive the relay token.
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")

    assert _run(relay_bridge_dir, monkeypatch, payload) == 0

    assert json.loads(capsysbinary.readouterr().out) == _ALLOW
    assert _Relay.requests == [("/hook/claude/memory-permission", "Bearer relay-token", payload)]


def test_hook_exits_nonblocking_without_a_relay_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    assert _run(tmp_path, monkeypatch, json.dumps(_PAYLOAD).encode("utf-8")) == 1

    captured = capsysbinary.readouterr()
    assert captured.out == b""
    assert b"memory-permission hook" in captured.err


def test_hook_exits_nonblocking_when_the_relay_refuses(
    relay_bridge_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsysbinary: pytest.CaptureFixture[bytes],
) -> None:
    monkeypatch.setattr(_Relay, "status", 401)

    assert _run(relay_bridge_dir, monkeypatch, json.dumps(_PAYLOAD).encode("utf-8")) == 1

    assert capsysbinary.readouterr().out == b""


def test_hook_does_not_send_an_oversized_payload(
    relay_bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _run(relay_bridge_dir, monkeypatch, b" " * 1_048_577) == 1

    assert _Relay.requests == []
