"""A tool hook sends its login and the call only to this account's own processes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread, Timer
from types import SimpleNamespace

import pytest

import omnigent.cli  # noqa: F401  (installs the fork patches)
from omnigent.harnesses.claude_native import bridge as claude_bridge
from omnigent.harnesses.codex_native import bridge as codex_bridge
from omnigent.host import local_server
from omnigent.runner import windows_server_port

pytestmark = pytest.mark.windows_only

SESSION = "conv_abc"
CLAUDE = "omnigent.harnesses.claude_native.hook"
CODEX = "omnigent.harnesses.codex_native.hook_windows"
LOGIN = {"Authorization": "Bearer login"}
REFUSED = "not verifiably this user's"
# Starts the hook as Windows does (`windows_hooks.py`), where the listener's process belongs to
# another account, or where no account name can be read.
_HOOK = """
import runpy, sys
import psutil
_, who, listener, module, *arguments = sys.argv
username = psutil.Process.username
def read(process):
    if who == "nobody":
        raise psutil.AccessDenied(process.pid)
    return "OTHER" if who == "other" and process.pid == int(listener) else username(process)
psutil.Process.username = read
sys.argv = [module, *arguments]
runpy.run_module(module, run_name="__main__", alter_sys=True)
"""


@pytest.fixture
def listener() -> Iterator[SimpleNamespace]:
    """Stands for the server, the relay or Codex's launcher, and notes each request."""
    received: list[tuple[str, str | None]] = []
    answer: dict[str, object] = {"result": "POLICY_ACTION_DENY", "reason": "judged"}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            received.append((self.path, self.headers.get("Authorization")))
            body = json.dumps(answer).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST

        def log_message(self, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_port}"
    yield SimpleNamespace(url=url, port=httpd.server_port, received=received, answer=answer)
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def bridges(
    listener: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[SimpleNamespace]:
    """The bridge folders of a Claude and a Codex session of the local server."""
    pidfile = tmp_path / "local_server.pid"
    monkeypatch.setattr(local_server, "_LOCAL_SERVER_PID_PATH", pidfile)
    monkeypatch.setattr(claude_bridge, "_TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(claude_bridge, "_BRIDGE_ROOT", tmp_path / "claude-native")
    monkeypatch.setattr(codex_bridge, "_BRIDGE_ROOT", tmp_path / "codex-native")
    windows_server_port.checks_listener.cache_clear()
    claude = claude_bridge.prepare_bridge_dir(SESSION, workspace=tmp_path)
    claude_bridge.write_active_session_id(claude, SESSION)
    codex = codex_bridge.prepare_bridge_dir(SESSION)
    codex_bridge.write_bridge_state(
        codex,
        codex_bridge.CodexNativeBridgeState(
            session_id=SESSION, socket_path="x", codex_home="x", thread_id="thread"
        ),
    )

    def start(*, local: bool) -> None:
        if local:
            pidfile.write_text(f"{os.getpid()}\n{listener.port}\n", encoding="utf-8")
        claude_bridge.build_hook_settings(
            claude, ap_server_url=listener.url, ap_auth_headers=LOGIN
        )
        codex_bridge.write_policy_hook_config(
            codex, ap_server_url=listener.url, ap_auth_headers=LOGIN
        )
        # A stopped server's pidfile is removed.
        pidfile.unlink(missing_ok=True)

    yield SimpleNamespace(folder={CLAUDE: claude, CODEX: codex}, start=start, data=tmp_path)
    windows_server_port.checks_listener.cache_clear()


def _run_hook(
    bridges: SimpleNamespace,
    module: str,
    command: str,
    *options: str,
    who: str,
    event: dict[str, object] | None = None,
    check: str | None = None,
) -> str:
    """Run a hook until it ends or refuses the listener; return what it wrote to stderr."""
    env = {k: v for k, v in os.environ.items() if k != local_server._REUSE_OWNER_CHECK_ENV_VAR}
    if check is not None:
        env[local_server._REUSE_OWNER_CHECK_ENV_VAR] = check
    arguments = [*([command] if command else []), "--bridge-dir", str(bridges.folder[module])]
    process = subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-X",
            "utf8",
            "-c",
            _HOOK,
            who,
            str(os.getpid()),
            module,
            *arguments,
            *options,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env={**env, "OMNIGENT_DATA_DIR": str(bridges.data)},
    )
    # A refused hook tries again for minutes.
    stop = Timer(60, process.kill)
    stop.start()
    written = ""
    try:
        call = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {}}
        process.stdin.write(json.dumps(event or {**call, "tool_use_id": "call"}))
        process.stdin.close()
        for line in process.stderr:
            written += line
            if REFUSED in line:
                break
    finally:
        stop.cancel()
        process.kill()
        process.wait()
        process.stderr.close()
    return written


_CLEAR = {"hook_event_name": "SessionStart", "source": "clear", "session_id": "new"}


@pytest.mark.parametrize(
    ("module", "command", "event"),
    [
        (CLAUDE, "evaluate-policy", None),
        (CLAUDE, "permission-request", None),
        (CLAUDE, "", _CLEAR),
        (CODEX, "evaluate-policy", None),
    ],
)
@pytest.mark.parametrize(
    ("who", "local", "sent"),
    [("me", True, True), ("other", True, False), ("other", False, True)],
    ids=["own server", "port taken", "server under a service account"],
)
def test_the_login_goes_to_the_own_server(
    bridges: SimpleNamespace,
    listener: SimpleNamespace,
    module: str,
    command: str,
    event: dict[str, object] | None,
    who: str,
    local: bool,
    sent: bool,
) -> None:
    bridges.start(local=local)

    written = _run_hook(bridges, module, command, who=who, event=event)

    assert (REFUSED in written) is not sent, written
    logins = {login for _path, login in listener.received}
    assert logins == ({LOGIN["Authorization"]} if sent else set()), written


@pytest.mark.parametrize("module", [CLAUDE, CODEX])
@pytest.mark.parametrize(
    ("who", "recorded", "check", "sent"),
    [
        ("me", False, None, True),
        ("other", True, None, False),
        # Without its domain an account may not read its own name: the recorded runner counts.
        ("nobody", True, None, True),
        ("nobody", False, None, False),
        # The user's way out when Windows does not say who listens.
        ("nobody", False, "0", True),
    ],
)
def test_the_port_of_a_crashed_runner_gets_no_call(
    bridges: SimpleNamespace,
    listener: SimpleNamespace,
    module: str,
    who: str,
    recorded: bool,
    check: str | None,
    sent: bool,
) -> None:
    pid = os.getpid() if recorded else 1
    relay = {"url": listener.url, "token": "relay", "session_id": SESSION, "pid": pid}
    (bridges.folder[module] / "tool_relay.json").write_text(json.dumps(relay), encoding="utf-8")

    written = _run_hook(bridges, module, "evaluate-policy", who=who, check=check)

    assert (REFUSED in written) is not sent, written
    expected = [("/policies/evaluate", "Bearer relay")] if sent else []
    assert listener.received == expected


@pytest.mark.parametrize(("who", "asked"), [("me", True), ("other", False)])
def test_codex_does_not_believe_another_accounts_launcher(
    bridges: SimpleNamespace, listener: SimpleNamespace, who: str, asked: bool
) -> None:
    """The launcher names the server that gets the login."""
    bridges.start(local=False)
    listener.answer |= {"session_id": SESSION, "server_url": listener.url, "relay": None}

    _run_hook(bridges, CODEX, "evaluate-policy", f"--ask-launcher={listener.url}/secret", who=who)

    assert [path for path, _login in listener.received[:1]] == (["/secret"] if asked else [])
    assert (LOGIN["Authorization"] in dict(listener.received).values()) is asked
