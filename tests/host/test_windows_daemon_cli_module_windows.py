"""Daemon wrappers use the module that binds them and decide stale records once."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.host import windows_daemon


def _cli(**overrides: Any) -> Any:
    calls: list[str] = []
    verdicts = overrides.pop("verdicts", [True])
    cli = SimpleNamespace(
        IS_WINDOWS=True,
        _STOP_TERMINATED="terminated",
        _STOP_DROPPED_STALE="stale",
        _delete_daemon_record=lambda record: calls.append("delete"),
        _pid_alive=lambda pid: False,
        _describe_pid=lambda pid: f"pid {pid}",
        _host_display_url=lambda target: target,
        calls=calls,
    )
    iterator = iter(verdicts)
    cli._pid_is_recorded_daemon = lambda record: next(iterator)
    for key, value in overrides.items():
        setattr(cli, key, value)
    return cli


def test_wrappers_read_the_module_they_are_given(monkeypatch: pytest.MonkeyPatch) -> None:
    cli = _cli(IS_WINDOWS=False)
    upstream_calls: list[Any] = []
    wrapper = windows_daemon.terminate_daemon(
        lambda record, **kw: upstream_calls.append(record) or "up", cli_module=cli
    )
    assert wrapper(SimpleNamespace(pid=1), force=False) == "up"
    stop = windows_daemon.stop_spawned_host_daemon_process(
        lambda spawned, **kw: upstream_calls.append(spawned), cli_module=cli
    )
    stop("spawned")
    assert upstream_calls == [SimpleNamespace(pid=1), "spawned"]


def test_windows_stale_record_is_decided_once_and_never_signalled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli = _cli(verdicts=[False, True])
    monkeypatch.setattr(
        windows_daemon.psutil, "Process", lambda pid: SimpleNamespace(create_time=lambda: 1.0)
    )
    upstream_calls: list[Any] = []
    wrapper = windows_daemon.terminate_daemon(
        lambda record, **kw: upstream_calls.append(record) or "up", cli_module=cli
    )
    record = SimpleNamespace(pid=7, target="t")
    assert wrapper(record, force=True) == "stale"
    assert upstream_calls == []
    assert cli.calls == ["delete"]


def test_windows_record_of_an_exited_daemon_is_dropped_as_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``host stop`` must not report "Stopped" for a daemon that had already exited."""
    cli = _cli()

    def _gone(pid: int) -> Any:
        raise windows_daemon.psutil.NoSuchProcess(pid)

    monkeypatch.setattr(windows_daemon.psutil, "Process", _gone)
    wrapper = windows_daemon.terminate_daemon(lambda record, **kw: "up", cli_module=cli)
    assert wrapper(SimpleNamespace(pid=7, target="t"), force=False) == "stale"
    assert cli.calls == ["delete"]
