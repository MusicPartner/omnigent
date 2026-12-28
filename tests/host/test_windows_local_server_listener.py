"""Windows reads who listens on a local server's port before a daemon's record is trusted."""

from __future__ import annotations

import logging
import os
import socket
from pathlib import Path
from types import SimpleNamespace

import httpx
import psutil
import pytest

from omnigent import _platform, cli
from omnigent.host import local_server

_URL = "http://127.0.0.1:8123"
_OWNERS = {1: "me", 2: "me", 3: "someone else"}  # nobody may read who runs the others
_CHILDREN = {50: [51, 52, 3]}
_CREATED = 1_000.0


@pytest.fixture(autouse=True)
def _windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", True)
    monkeypatch.setattr(local_server.sys, "platform", "win32")
    monkeypatch.setattr(local_server, "_loopback_listener_uids", lambda port: None)
    monkeypatch.delenv(local_server._REUSE_OWNER_CHECK_ENV_VAR, raising=False)


def _listen(monkeypatch: pytest.MonkeyPatch, *listeners: tuple[str, int, int]) -> None:
    def process(pid: int = 1) -> SimpleNamespace:
        def username() -> str:
            if pid not in _OWNERS:
                raise psutil.AccessDenied(pid)
            return _OWNERS[pid]

        return SimpleNamespace(
            username=username,
            create_time=lambda: _CREATED,
            children=lambda recursive: [
                SimpleNamespace(pid=child) for child in _CHILDREN.get(pid, []) if recursive
            ],
        )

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
        ([], True),  # whoever takes the free port gets the request
        ([("127.0.0.1", 8123, 2)], False),
        ([("127.0.0.1", 8123, 3)], True),
        ([("127.0.0.1", 8123, 99)], True),  # its owner cannot be read
        ([("127.0.0.1", 9000, 3), ("192.0.2.1", 8123, 3)], True),  # none on loopback
        ([("127.0.0.1", 8123, 2), ("192.0.2.1", 8123, 3)], False),
        ([("0.0.0.0", 8123, 3)], True),
        ([("::1", 8123, 2), ("0.0.0.0", 8123, 3)], True),
        # The listener on the loopback address takes its connections.
        ([("127.0.0.1", 8123, 2), ("0.0.0.0", 8123, 3)], False),
        ([("127.0.0.1", 8123, 2), ("127.0.0.1", 8123, 3)], True),
    ],
)
def test_only_a_listener_of_this_account_is_trusted(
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


def test_the_recorded_server_is_not_reused_when_windows_cannot_list_listeners(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(kind: str) -> None:
        raise psutil.AccessDenied

    monkeypatch.setattr(local_server.psutil, "net_connections", refuse)
    assert not local_server._reused_server_listener_is_ours(8123, 1)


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


def _write_pidfile(monkeypatch: pytest.MonkeyPatch, path: Path, written: float) -> None:
    path.write_text("50\n8123\n", encoding="utf-8")
    os.utime(path, (written, written))
    monkeypatch.setattr(local_server, "_LOCAL_SERVER_PID_PATH", path)


@pytest.mark.parametrize(
    ("listeners", "written", "refusal"),
    [
        ([50], _CREATED, None),
        ([51], _CREATED + 5, None),  # the recorded launcher's child listens
        ([51, 52], _CREATED + 5, None),
        ([50], _CREATED - 5, "could not be verified"),  # the pid was reused
        ([99], _CREATED + 5, "could not be verified"),
        ([51, 99], _CREATED + 5, "could not be verified"),
        ([51, 3], _CREATED + 5, "not this user's"),
    ],
)
def test_an_unreadable_listener_must_be_the_recorded_server(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    listeners: list[int],
    written: float,
    refusal: str | None,
) -> None:
    _listen(monkeypatch, *(("127.0.0.1", 8123, pid) for pid in listeners))
    _write_pidfile(monkeypatch, tmp_path / "local_server.pid", written)
    with caplog.at_level(logging.WARNING, logger=local_server._logger.name):
        assert local_server._reused_server_listener_is_ours(8123, 50) is (refusal is None)
    assert [refusal in record.getMessage() for record in caplog.records] == [True] * bool(refusal)


@pytest.mark.parametrize("error", [psutil.AccessDenied(), OSError(1789, "no domain")])
def test_the_recorded_server_is_reused_when_the_own_account_has_no_readable_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: Exception
) -> None:
    def username() -> str:
        raise error

    _write_pidfile(monkeypatch, tmp_path / "local_server.pid", _CREATED + 5)
    for listener, reused in ((51, True), (2, False)):
        _listen(monkeypatch, ("127.0.0.1", 8123, listener))
        others = local_server.psutil.Process
        monkeypatch.setattr(
            local_server.psutil,
            "Process",
            lambda pid=None, others=others: (
                others(pid) if pid else SimpleNamespace(username=username)
            ),
        )
        assert local_server._reused_server_listener_is_ours(8123, 50) is reused


def test_no_second_server_starts_beside_one_run_as_administrator(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def must_not_spawn(*_args: object, **_options: object) -> None:
        raise AssertionError("a second server was started on the same data folder")

    _listen(monkeypatch, ("127.0.0.1", 8123, 51))
    _write_pidfile(monkeypatch, tmp_path / "local_server.pid", _CREATED + 5)
    monkeypatch.setattr(local_server, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(httpx, "get", lambda url, **_options: httpx.Response(200))
    monkeypatch.setattr(
        local_server, "server_config_signature", lambda two_process=False, **_: str(two_process)
    )
    monkeypatch.setattr(local_server, "_read_local_server_sig", lambda: "False")
    monkeypatch.setattr(local_server, "_spawn_local_server", must_not_spawn)

    startup = local_server.ensure_local_omnigent_server()
    assert (startup.url, startup.spawned) == (_URL, False)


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
