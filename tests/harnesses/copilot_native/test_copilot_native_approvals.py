"""Copilot's permission questions as web cards, with the hook started as the CLI starts it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import psutil
import pytest

from omnigent.harnesses.copilot_native import bridge
from tests._helpers.polling import poll_until

_BEARER = "launch-bearer"
_REQUEST = {
    "toolName": "powershell",
    "toolInput": {"command": "echo 'Grüße & 日本語'"},
    "cwd": "/repo",
}
# Copilot's part: start the hook's shell and wait for its answer.
_CALLER = "import subprocess, sys; sys.exit(subprocess.run(sys.argv[1:]).returncode)"


class _Server(ThreadingHTTPServer):
    """Answers a card with ``status`` and ``answer``, or holds it open while ``answer`` is None."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.status = 200
        self.answer: bytes | None = b""
        self.requests: list[tuple[str, str | None, dict[str, Any]]] = []
        self.dropped = threading.Event()


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, self.headers["Authorization"], body))
        if self.server.answer is None:
            self.connection.settimeout(60)
            try:
                gone = self.connection.recv(1) == b""
            except ConnectionError:
                gone = True
            if gone:
                self.server.dropped.set()
            self.close_connection = True
            return
        self.send_response(self.server.status)
        self.send_header("Content-Length", str(len(self.server.answer)))
        self.end_headers()
        self.wfile.write(self.server.answer)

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
        "omnigent.runner._entry._make_auth_token_factory", lambda **_kwargs: lambda: _BEARER
    )
    return root / "session"


def _shell_command(plugin_dir: Path) -> list[str]:
    """Return the command line the CLI starts for the plugin's permission hook."""
    hooks = json.loads((plugin_dir / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    (entry,) = hooks["permissionRequest"]
    if sys.platform == "win32":
        return ["pwsh.exe", "-nop", "-nol", "-c", entry["powershell"]]
    return ["bash", "-c", entry["bash"]]


def _ask(plugin_dir: Path, home: Path) -> subprocess.Popen[bytes]:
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
    process.stdin.write(json.dumps(_REQUEST, ensure_ascii=False).encode())
    process.stdin.close()
    process.stdin = None
    return process


def _verdict(**decision: str) -> bytes:
    return json.dumps({"hookSpecificOutput": {"decision": decision}}).encode()


@pytest.mark.parametrize(
    ("status", "answer", "expected"),
    [
        pytest.param(200, _verdict(behavior="allow"), {"behavior": "allow"}, id="approve"),
        pytest.param(
            200,
            _verdict(behavior="deny", message="Nicht jetzt, Å"),
            {"behavior": "deny", "message": "Nicht jetzt, Å"},
            id="reject",
        ),
        # ``{}`` leaves the question to Copilot's own prompt in the terminal.
        pytest.param(200, b"", {}, id="no-answer"),
        pytest.param(401, b"", {}, id="expired-bearer"),
        pytest.param(None, b"", {}, id="server-away"),
    ],
)
def test_the_hook_returns_the_cards_answer(
    server: _Server,
    bridge_dir: Path,
    tmp_path: Path,
    status: int | None,
    answer: bytes,
    expected: dict[str, str],
) -> None:
    plugin_dir = bridge.write_approval_plugin(
        bridge_dir, server_url=server.url, session_id="conv_1"
    )
    if status is None:
        server.shutdown()
        server.server_close()
    else:
        server.status, server.answer = status, answer
    process = _ask(plugin_dir, tmp_path / "home")
    output, _ = process.communicate(timeout=90)
    assert process.returncode == 0
    assert json.loads(output) == expected
    if status is not None:
        path, authorization, body = server.requests[0]
        assert path == "/v1/sessions/conv_1/hooks/permission-request"
        assert authorization == f"Bearer {_BEARER}"
        assert body["tool_input"] == _REQUEST["toolInput"]


@pytest.mark.parametrize("ended", ["shell", "copilot"])
def test_no_card_stays_open_once_its_asker_is_gone(
    server: _Server, bridge_dir: Path, tmp_path: Path, ended: str
) -> None:
    """The dropped connection is what closes the card on the server."""
    server.answer = None
    plugin_dir = bridge.write_approval_plugin(
        bridge_dir, server_url=server.url, session_id="conv_1"
    )
    asker = _ask(plugin_dir, tmp_path / "home")
    copilot = psutil.Process(asker.pid)
    hook: list[psutil.Process] = []
    try:
        poll_until(lambda: server.requests, timeout_s=60, interval_s=0.1)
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


def test_the_plugin_names_no_secret_and_only_adds_the_windows_command(
    bridge_dir: Path,
) -> None:
    plugin_dir = bridge.write_approval_plugin(
        bridge_dir, server_url="https://example.test", session_id="conv_1"
    )
    text = (plugin_dir / "hooks.json").read_text(encoding="utf-8")
    assert _BEARER not in text and "example.test" not in text
    hooks = json.loads(text)["hooks"]
    assert list(hooks) == ["permissionRequest"]
    (entry,) = hooks["permissionRequest"]
    added = {"powershell"} if sys.platform == "win32" else set()
    assert set(entry) == {"type", "bash", "timeoutSec"} | added


@pytest.mark.windows_only
def test_only_the_user_reads_the_login(bridge_dir: Path) -> None:
    bridge.write_approval_plugin(
        bridge_dir, server_url="https://example.test", session_id="conv_1"
    )
    login = bridge_dir / bridge._APPROVAL_HOOK_WRAPPER
    assert _BEARER in login.read_text(encoding="utf-8")
    readers = subprocess.run(
        ["icacls", str(login)], check=True, capture_output=True, text=True, errors="replace"
    ).stdout
    # One "name:(rights)" entry: the user's own.
    assert readers.count(":(") == 1


@pytest.mark.windows_only
def test_a_hook_that_cannot_start_leaves_the_question_to_copilot(
    bridge_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An update can replace the interpreter while the terminal is open."""
    monkeypatch.setattr(sys, "executable", str(tmp_path / "gone" / "python.exe"))
    plugin_dir = bridge.write_approval_plugin(
        bridge_dir, server_url="https://example.test", session_id="conv_1"
    )
    result = subprocess.run(_shell_command(plugin_dir), capture_output=True, timeout=60)
    assert (result.returncode, result.stdout) == (0, b"")
