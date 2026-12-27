"""Another Windows account takes the port of a stopped local server: it gets no login."""

from __future__ import annotations

import asyncio
import os
import socket
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import httpx
import psutil
import pytest

import omnigent.cli  # noqa: F401  (installs the fork patches)
from omnigent.host import local_server
from omnigent.runner import _entry, windows_server_port
from omnigent.runner.transports.ws_tunnel import serve

pytestmark = pytest.mark.windows_only


@pytest.fixture(autouse=True)
def _own_pidfile(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.delenv(local_server._REUSE_OWNER_CHECK_ENV_VAR, raising=False)
    monkeypatch.setattr(local_server, "_LOCAL_SERVER_PID_PATH", tmp_path / "local_server.pid")
    windows_server_port.checks_listener.cache_clear()
    yield
    windows_server_port.checks_listener.cache_clear()


def _record(pid: int, port: int) -> None:
    local_server._LOCAL_SERVER_PID_PATH.write_text(f"{pid}\n{port}\n", encoding="utf-8")


def _set_foreign(monkeypatch: pytest.MonkeyPatch, *answers: bool) -> list[str]:
    """Answer each look at the listener's owner in turn; return the URLs looked at."""
    remaining = list(answers)
    looked: list[str] = []

    def is_foreign(url: str) -> bool:
        looked.append(url)
        return remaining.pop(0)

    monkeypatch.setattr(local_server, "local_url_has_foreign_listener", is_foreign)
    return looked


@pytest.fixture
def server() -> Iterator[SimpleNamespace]:
    """A server that notes the login of every request."""
    logins: list[str | None] = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            logins.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    yield SimpleNamespace(port=port, url=f"http://127.0.0.1:{port}", logins=logins)
    httpd.shutdown()
    httpd.server_close()


async def _get(url: str, *, times: int = 1) -> None:
    auth = _entry._RunnerDatabricksAuth(lambda: "runner-login", server_url=url)
    async with httpx.AsyncClient(base_url=url, auth=auth, trust_env=False) as client:
        for _ in range(times):
            (await client.get("/health")).raise_for_status()


async def test_a_callback_sends_no_login_to_another_account(
    server: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hooks of GitHub Copilot and Claude reach the server through these callbacks."""
    _record(os.getpid(), server.port)
    await _get(server.url)
    assert server.logins == ["Bearer runner-login"]

    # The server stopped: its pidfile is gone, and another account listens on the port.
    local_server._LOCAL_SERVER_PID_PATH.unlink()
    looked = _set_foreign(monkeypatch, True)
    with pytest.raises(httpx.ConnectError, match="not verifiably this user's") as refused:
        await _get(server.url)
    assert refused.value.request.url.path == "/health"
    assert looked == [server.url]
    assert server.logins == ["Bearer runner-login"]


async def test_an_open_connection_is_checked_once(
    server: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record(os.getpid(), server.port)
    looked = _set_foreign(monkeypatch, False)
    await _get(server.url, times=3)
    assert (len(server.logins), len(looked)) == (3, 1)


async def test_another_loopback_server_is_reached_without_a_check(
    server: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Such as a port published by Docker, or a shared server under a service account."""
    _record(os.getpid(), server.port + 1)
    looked = _set_foreign(monkeypatch)
    await _get(server.url)
    assert (len(server.logins), looked) == (1, [])


async def test_the_runner_tunnel_waits_while_another_account_has_the_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _record(os.getpid(), 6767)
    looked = _set_foreign(monkeypatch, False, True, True, False)
    monkeypatch.setattr(serve, "_INITIAL_RECONNECT_DELAY_S", 0.0)
    connected: list[int] = []
    shutdown = asyncio.Event()

    async def serve_once(_app: object, **_options: object) -> None:
        connected.append(len(looked))
        # A stopped server removes its pidfile; the check goes on.
        local_server._LOCAL_SERVER_PID_PATH.unlink(missing_ok=True)
        if len(connected) == 2:
            shutdown.set()
        raise ConnectionRefusedError("dropped")

    monkeypatch.setattr(serve, "_serve_tunnel_once", serve_once)
    await asyncio.wait_for(
        serve.serve_tunnel(
            None,
            server_url="http://127.0.0.1:6767",
            runner_id="runner_0123456789abcdef",
            runner_version="0.1.0",
            auth_token="bearer",
            tunnel_token="binding",
            shutdown_event=shutdown,
        ),
        timeout=30,
    )
    assert connected == [1, 4]


@pytest.mark.parametrize(
    ("url", "checked"),
    [
        ("http://127.0.0.1:6767", True),
        ("http://localhost:6767", True),
        ("http://127.0.0.1:8080", False),
        ("https://server.example.com:6767", False),
    ],
)
def test_only_the_recorded_server_is_checked(url: str, checked: bool) -> None:
    _record(os.getpid(), 6767)
    assert serve._targets_recorded_local_server(url) is checked


def test_the_real_check_accepts_this_accounts_own_server() -> None:
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        assert local_server.local_url_has_foreign_listener(f"http://127.0.0.1:{port}") is False


def _unreadable_owner(monkeypatch: pytest.MonkeyPatch, port: int, pid: int) -> None:
    """*pid* listens on *port* and nobody may read its account, as for an administrator's."""
    real = psutil.Process
    me = real().username()

    class Process(real):
        def username(self) -> str:
            if self.pid == pid and self._asked:
                raise psutil.AccessDenied(pid)
            return me

        def __init__(self, asked: int | None = None) -> None:
            super().__init__(asked)
            self._asked = asked is not None

    listener = SimpleNamespace(
        laddr=SimpleNamespace(ip="127.0.0.1", port=port), pid=pid, status=psutil.CONN_LISTEN
    )
    monkeypatch.setattr(local_server.psutil, "net_connections", lambda kind: [listener])
    monkeypatch.setattr(local_server.psutil, "Process", Process)


@pytest.mark.parametrize(
    ("recorded_port", "written_after_start", "foreign"),
    [(6767, True, False), (6767, False, True), (6768, True, True)],
)
def test_a_server_started_as_administrator_is_the_recorded_one(
    monkeypatch: pytest.MonkeyPatch,
    recorded_port: int,
    written_after_start: bool,
    foreign: bool,
) -> None:
    pid = os.getpid()
    born = psutil.Process(pid).create_time()
    _record(pid, recorded_port)
    written = born + (5 if written_after_start else -5)
    os.utime(local_server._LOCAL_SERVER_PID_PATH, (written, written))
    _unreadable_owner(monkeypatch, 6767, pid)
    assert local_server.local_url_has_foreign_listener("http://127.0.0.1:6767") is foreign


def test_an_unreadable_list_of_listeners_refuses_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(kind: str) -> None:
        raise psutil.AccessDenied

    monkeypatch.setattr(local_server.psutil, "net_connections", refuse)
    assert local_server.local_url_has_foreign_listener("http://127.0.0.1:6767") is False


@pytest.mark.parametrize(
    ("listener", "written", "starts"),
    [
        ("another account", -5, True),  # an own program has the pid of the dead server
        ("another account", 5, False),  # the server lives; who listens is not known
        ("the recorded process", -5, False),  # the clock was set back: it is still the server
    ],
)
def test_a_reused_pid_does_not_stop_a_new_server(
    monkeypatch: pytest.MonkeyPatch, listener: str, written: int, starts: bool
) -> None:
    """Otherwise the refusal suggests to switch the check off while the port is taken."""
    pid = os.getpid()
    born = psutil.Process(pid).create_time()
    _record(pid, 6767)
    os.utime(local_server._LOCAL_SERVER_PID_PATH, (born + written, born + written))
    _unreadable_owner(monkeypatch, 6767, pid if listener == "the recorded process" else 4)
    monkeypatch.setattr(local_server, "_process_uses_local_data_dir", lambda pid: True)
    monkeypatch.setattr(local_server, "_listener_ownership", lambda port, pid: None)
    if starts:
        local_server._raise_if_recorded_server_unverifiable()
    else:
        with pytest.raises(local_server.LocalServerStartupError, match="could not be verified"):
            local_server._raise_if_recorded_server_unverifiable()
