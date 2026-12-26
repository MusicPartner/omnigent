"""Windows reads who listens on a local server's port before a daemon's record is trusted."""

from __future__ import annotations

import socket
from types import SimpleNamespace

import httpx
import psutil
import pytest

from omnigent import _platform, cli
from omnigent.host import local_server

_URL = "http://127.0.0.1:8123"
_OWNERS = {1: "me", 2: "me", 3: "someone else"}


@pytest.fixture(autouse=True)
def _windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", True)
    monkeypatch.setattr(local_server.sys, "platform", "win32")
    monkeypatch.setattr(local_server, "_loopback_listener_uids", lambda port: None)
    monkeypatch.delenv(local_server._REUSE_OWNER_CHECK_ENV_VAR, raising=False)


def _listen(monkeypatch: pytest.MonkeyPatch, *listeners: tuple[str, int, int]) -> None:
    def process(pid: int = 1) -> SimpleNamespace:
        if pid not in _OWNERS:
            raise psutil.AccessDenied(pid)
        return SimpleNamespace(username=lambda: _OWNERS[pid])

    connections = [
        SimpleNamespace(
            laddr=SimpleNamespace(ip=ip, port=port), pid=pid, status=psutil.CONN_LISTEN
        )
        for ip, port, pid in listeners
    ]
    monkeypatch.setattr(local_server.psutil, "net_connections", lambda kind: connections)
    monkeypatch.setattr(local_server.psutil, "Process", process)


@pytest.mark.parametrize(
    ("listeners", "foreign"),
    [
        ([], False),
        ([("127.0.0.1", 8123, 2)], False),
        ([("127.0.0.1", 8123, 3)], True),
        ([("127.0.0.1", 8123, 99)], True),  # its owner cannot be read
        ([("127.0.0.1", 9000, 3), ("192.0.2.1", 8123, 3)], False),
        ([("0.0.0.0", 8123, 3)], True),
        ([("::1", 8123, 2), ("0.0.0.0", 8123, 3)], True),
        # The listener on the loopback address takes its connections.
        ([("127.0.0.1", 8123, 2), ("0.0.0.0", 8123, 3)], False),
        ([("127.0.0.1", 8123, 2), ("127.0.0.1", 8123, 3)], True),
    ],
)
def test_only_a_listener_of_another_account_is_foreign(
    monkeypatch: pytest.MonkeyPatch, listeners: list[tuple[str, int, int]], foreign: bool
) -> None:
    _listen(monkeypatch, *listeners)
    assert local_server.local_url_has_foreign_listener(_URL) is foreign
    assert local_server._reused_server_listener_is_ours(8123, 1) is not foreign


@pytest.mark.parametrize(
    ("host", "foreign"), [("127.0.0.1", False), ("localhost", True), ("[::1]", True)]
)
def test_a_foreign_ipv6_listener_counts_for_the_hosts_that_reach_it(
    monkeypatch: pytest.MonkeyPatch, host: str, foreign: bool
) -> None:
    _listen(monkeypatch, ("127.0.0.1", 8123, 2), ("::1", 8123, 3))
    assert local_server.local_url_has_foreign_listener(f"http://{host}:8123") is foreign


def test_the_owner_check_can_be_switched_off(monkeypatch: pytest.MonkeyPatch) -> None:
    _listen(monkeypatch, ("127.0.0.1", 8123, 3))
    monkeypatch.setenv(local_server._REUSE_OWNER_CHECK_ENV_VAR, "0")
    assert local_server.local_url_has_foreign_listener(_URL) is False
    assert local_server._reused_server_listener_is_ours(8123, 1)


def test_the_recorded_server_is_reused_when_windows_cannot_list_listeners(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(kind: str) -> None:
        raise psutil.AccessDenied

    monkeypatch.setattr(local_server.psutil, "net_connections", refuse)
    assert local_server._reused_server_listener_is_ours(8123, 1)


@pytest.mark.parametrize(("owner", "url"), [(2, _URL), (3, None)])
def test_a_recorded_port_of_another_account_gets_no_request(
    monkeypatch: pytest.MonkeyPatch, owner: int, url: str | None
) -> None:
    probes: list[str] = []

    def health(url: str, **_options: object) -> httpx.Response:
        probes.append(url)
        return httpx.Response(200)

    _listen(monkeypatch, ("127.0.0.1", 8123, owner))
    monkeypatch.setattr(local_server, "_read_local_server_pid_file", lambda: (1, 8123))
    monkeypatch.setattr(local_server, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(httpx, "get", health)

    assert cli._daemon_base_url(_record(None)) == url
    assert local_server.local_server_still_serves(_URL) is (url is not None)
    assert probes == ([f"{_URL}/health"] if url else [])


def _record(resolved_server_url: str | None) -> cli._HostDaemonRecord:
    return cli._HostDaemonRecord(
        pid=4242,
        target="local",
        mode="local",
        server_url=None,
        log_path="daemon.log",
        started_at=1,
        resolved_server_url=resolved_server_url,
    )


@pytest.mark.windows_only
def test_a_local_daemon_keeps_its_recorded_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "local_server_url_if_healthy", lambda: None)
    with socket.create_server(("127.0.0.1", 0)) as listener:
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        assert cli._daemon_base_url(_record(url)) == url
