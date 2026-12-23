"""Windows exclusive-bind policy for loopback listeners."""

from __future__ import annotations

import logging
import os
import socket
import types
from http.server import BaseHTTPRequestHandler

import pytest

from omnigent.host import windows_sockets
from omnigent.host.windows_sockets import set_listener_reuse_option


class _FakeSock:
    def __init__(self) -> None:
        self.calls: list[tuple[int, int, int]] = []

    def setsockopt(self, level: int, opt: int, value: int) -> None:
        self.calls.append((level, opt, value))


def test_windows_uses_exclusive_addr_not_reuse(monkeypatch: pytest.MonkeyPatch) -> None:
    """A second Windows process must not share an already-bound port."""
    monkeypatch.setattr(windows_sockets, "os", types.SimpleNamespace(name="nt"))
    monkeypatch.setattr(socket, "SO_EXCLUSIVEADDRUSE", -5, raising=False)
    sock = _FakeSock()
    set_listener_reuse_option(sock)  # type: ignore[arg-type]
    assert sock.calls == [(socket.SOL_SOCKET, -5, 1)]


def test_posix_keeps_reuseaddr(monkeypatch: pytest.MonkeyPatch) -> None:
    """POSIX restarts still bind through TIME_WAIT."""
    monkeypatch.setattr(windows_sockets, "os", types.SimpleNamespace(name="posix"))
    sock = _FakeSock()
    set_listener_reuse_option(sock)  # type: ignore[arg-type]
    assert sock.calls == [(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)]


@pytest.mark.skipif(os.name != "nt", reason="Windows port-sharing semantics")
def test_windows_second_bind_to_held_port_fails() -> None:
    with socket.socket() as first, socket.socket() as second:
        set_listener_reuse_option(first)
        first.bind(("127.0.0.1", 0))
        first.listen()
        port = first.getsockname()[1]
        set_listener_reuse_option(second)
        with pytest.raises(OSError):
            second.bind(("127.0.0.1", port))


@pytest.mark.skipif(os.name != "nt", reason="Windows port-sharing semantics")
def test_windows_reuseaddr_client_cannot_alias_exclusive_listener() -> None:
    with socket.socket() as first, socket.socket() as hijacker:
        set_listener_reuse_option(first)
        first.bind(("127.0.0.1", 0))
        first.listen()
        hijacker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with pytest.raises(OSError):
            hijacker.bind(("127.0.0.1", first.getsockname()[1]))


@pytest.mark.skipif(os.name != "nt", reason="Windows port-sharing semantics")
def test_local_server_probe_rejects_exclusively_held_port() -> None:
    from omnigent.host.local_server import pick_local_port

    with socket.socket() as held:
        set_listener_reuse_option(held)
        held.bind(("127.0.0.1", 0))
        held.listen()
        port = held.getsockname()[1]
        assert pick_local_port(port) != port


@pytest.mark.skipif(os.name != "nt", reason="Windows port-sharing semantics")
def test_local_server_probe_rejects_port_held_by_reuse_listener() -> None:
    """A running server bound uvicorn-style must not be handed out again."""
    from omnigent.host.local_server import pick_local_port

    with socket.socket() as held:
        held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        held.bind(("127.0.0.1", 0))
        held.listen()
        port = held.getsockname()[1]
        assert pick_local_port(port) != port


def test_a_host_without_unix_sockets_says_so_once_at_info(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A platform that has no Unix socket is not a fault to warn about."""
    from omnigent.host import workspace_binding

    monkeypatch.delattr(socket, "AF_UNIX", raising=False)
    caplog.set_level(logging.DEBUG, logger=workspace_binding.__name__)

    assert workspace_binding.bind_workspace_socket() is None

    records = [r for r in caplog.records if r.name == workspace_binding.__name__]
    assert [(r.levelno, r.exc_info) for r in records] == [(logging.INFO, None)]


@pytest.mark.skipif(os.name != "nt", reason="Windows port-sharing semantics")
def test_bridge_servers_do_not_share_a_port() -> None:
    from omnigent.harnesses.claude_native.bridge import _start_bridge_http_server

    httpd, _ = _start_bridge_http_server(BaseHTTPRequestHandler)
    try:
        port = httpd.server_address[1]
        with socket.socket() as s:
            set_listener_reuse_option(s)
            with pytest.raises(OSError):
                s.bind(("127.0.0.1", port))
    finally:
        httpd.server_close()
