"""Tests for the Windows logon autostart backend, using a fake Run key."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from omnigent._fork import windows_host_service
from omnigent.host import service, windows_service


class FakeRunKey:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.approvals: dict[str, bytes] = {}

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def set(self, name: str, command: str) -> None:
        self.values[name] = command

    def delete(self, name: str) -> None:
        self.values.pop(name, None)

    def get_approval(self, name: str) -> bytes | None:
        return self.approvals.get(name)

    def set_approval(self, name: str, state: bytes) -> None:
        self.approvals[name] = state

    def delete_approval(self, name: str) -> None:
        self.approvals.pop(name, None)


DISABLED_IN_STARTUP_APPS = b"\x03" + bytes(range(1, 12))  # 03 plus a FILETIME of the change
ENABLED_IN_STARTUP_APPS = b"\x02" + bytes(11)
STARTABLE_ENTRY = subprocess.list2cmdline([sys.executable, "-m", "host"])


@pytest.fixture
def fake_system(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, object]:
    run_key = FakeRunKey()
    events: list[tuple[str, ...]] = []
    python = tmp_path / "python" / "python.exe"
    python.parent.mkdir()
    python.write_text("")
    (python.parent / "pythonw.exe").write_text("")
    monkeypatch.setattr(windows_service, "_RUN_KEY", run_key)
    monkeypatch.setattr(windows_service.sys, "executable", str(python))
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(windows_service, "is_windows", lambda: True)
    monkeypatch.setattr(
        windows_service,
        "start_hidden_host",
        lambda server_url, env=None: events.append(("start", server_url or "")),
    )
    monkeypatch.setattr(windows_service, "_stop_running_hosts", lambda: events.append(("stop",)))
    return {"run_key": run_key, "events": events, "pythonw": str(python.parent / "pythonw.exe")}


def test_enable_writes_hidden_logon_command_and_starts_host(
    fake_system: dict[str, object],
) -> None:
    run_key, events = fake_system["run_key"], fake_system["events"]

    installed = windows_service.enable("https://example.com", environment={"TOKEN": "secret"})

    command = run_key.values["OmnigentHost"]
    assert command == subprocess.list2cmdline(
        [
            str(fake_system["pythonw"]),
            "-P",
            "-m",
            "omnigent.host.windows_service",
            "--server",
            "https://example.com",
        ]
    )
    assert "secret" not in command
    assert events == [("stop",), ("start", "https://example.com")]
    assert installed.label == "OmnigentHost"


def test_enable_local_mode_and_twice_replaces(fake_system: dict[str, object]) -> None:
    run_key = fake_system["run_key"]

    windows_service.enable("https://one.example.com", environment={})
    windows_service.enable(None, environment={})

    assert list(run_key.values) == ["OmnigentHost"]
    assert run_key.values["OmnigentHost"].endswith("omnigent.host.windows_service --local")


def test_disable_removes_entry_and_stops_host(fake_system: dict[str, object]) -> None:
    run_key, events = fake_system["run_key"], fake_system["events"]
    windows_service.enable(None, environment={})
    events.clear()

    windows_service.disable()

    assert run_key.values == {}
    assert events == [("stop",)]
    windows_service.disable()  # already removed: not an error


def test_validate_reports_missing_interpreter(
    fake_system: dict[str, object], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(windows_service.sys, "executable", str(tmp_path / "missing.exe"))

    with pytest.raises(service.HostServiceError, match="Cannot find the Python interpreter"):
        windows_service.validate(None, environment={})


def test_enable_reports_registry_failure(
    fake_system: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _deny(name: str, command: str) -> None:
        raise PermissionError("blocked by policy")

    monkeypatch.setattr(fake_system["run_key"], "set", _deny)

    with pytest.raises(service.HostServiceError, match="blocked by policy"):
        windows_service.enable(None, environment={})
    assert fake_system["events"] == []


def test_service_functions_route_by_platform(
    fake_system: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    routed = windows_host_service._wrap(lambda *a, **k: "upstream", "disable")
    assert routed().label == "OmnigentHost"

    monkeypatch.setattr(windows_service, "is_windows", lambda: False)
    assert routed() == "upstream"
    assert fake_system["run_key"].values == {}


@pytest.mark.skipif(
    not hasattr(subprocess, "CREATE_NO_WINDOW"), reason="Windows process creation flags"
)
def test_launcher_starts_the_service_entry_with_a_hidden_console(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A host without any console gives every child it starts (psmux, shells, runners,
    # harness CLIs) a window of its own; a hidden console is inherited instead.
    python = tmp_path / "python" / "pythonw.exe"
    python.parent.mkdir()
    python.write_text("")
    (python.parent / "python.exe").write_text("")
    monkeypatch.setattr(windows_service.sys, "executable", str(python))
    # The launcher refreshes the logon entry, which must not be this machine's own.
    monkeypatch.setattr(windows_service, "_RUN_KEY", FakeRunKey())
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "state"))
    started: list[dict[str, object]] = []

    def fake_popen(args: list[str], **kwargs: object) -> None:
        started.append({"args": args, **kwargs})

    monkeypatch.setattr(windows_service.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        windows_service.sys, "argv", ["launcher", "--server", "https://example.com"]
    )

    assert windows_service.main() == 0

    [call] = started
    assert call["args"] == [
        str(python.parent / "python.exe"),
        "-X",
        "utf8",
        "-P",
        "-m",
        "omnigent.host.service_entry",
        "--server",
        "https://example.com",
    ]
    flags = call["creationflags"]
    assert flags & 0x0800_0000  # CREATE_NO_WINDOW: a hidden console, inherited by children
    assert not flags & 0x0000_0008  # never DETACHED_PROCESS: no console at all
    assert call["stdin"] is subprocess.DEVNULL


def test_logon_command_prefers_the_windowless_omnigent_launcher(
    fake_system: dict[str, object],
) -> None:
    launcher = Path(str(fake_system["pythonw"])).with_name("omnigent-host.exe")
    launcher.write_text("")

    assert windows_service.logon_command(None) == subprocess.list2cmdline(
        [str(launcher), "-P", "-m", "omnigent.host.windows_service", "--local"]
    )


def test_enable_turns_autostart_back_on_after_startup_apps_disabled_it(
    fake_system: dict[str, object],
) -> None:
    run_key = fake_system["run_key"]
    run_key.approvals["OmnigentHost"] = DISABLED_IN_STARTUP_APPS

    installed = windows_service.enable(None, environment={})

    assert run_key.approvals == {"OmnigentHost": ENABLED_IN_STARTUP_APPS}
    assert installed.reenabled_in_startup_apps is True


@pytest.mark.parametrize("approval", [None, ENABLED_IN_STARTUP_APPS])
def test_enable_leaves_other_startup_approvals_alone(
    fake_system: dict[str, object], approval: bytes | None
) -> None:
    run_key = fake_system["run_key"]
    if approval is not None:
        run_key.approvals["OmnigentHost"] = approval

    installed = windows_service.enable(None, environment={})

    assert run_key.approvals == ({} if approval is None else {"OmnigentHost": approval})
    assert installed.reenabled_in_startup_apps is False


def test_disable_removes_the_startup_approval(fake_system: dict[str, object]) -> None:
    run_key, events = fake_system["run_key"], fake_system["events"]
    windows_service.enable(None, environment={})
    run_key.approvals["OmnigentHost"] = DISABLED_IN_STARTUP_APPS
    events.clear()

    windows_service.disable()

    assert run_key.approvals == {}
    assert events == [("stop",)]


@pytest.mark.parametrize(
    ("entry", "approval", "state"),
    [
        (None, None, "not_set_up"),
        (STARTABLE_ENTRY, None, "on"),
        (STARTABLE_ENTRY, ENABLED_IN_STARTUP_APPS, "on"),
        ("entry", DISABLED_IN_STARTUP_APPS, "off"),
        ("entry", b"\x07" + bytes(11), "off"),
        (STARTABLE_ENTRY, b"\x06" + bytes(11), "on"),
        ('"C:/removed folder/pythonw.exe" -m host', None, "broken"),
        (None, DISABLED_IN_STARTUP_APPS, "not_set_up"),
    ],
)
def test_autostart_state_reads_the_run_value_and_startup_approval(
    fake_system: dict[str, object], entry: str | None, approval: bytes | None, state: str
) -> None:
    run_key = fake_system["run_key"]
    if entry is not None:
        run_key.values["OmnigentHost"] = entry
    if approval is not None:
        run_key.approvals["OmnigentHost"] = approval

    assert windows_service.autostart_state() == state


def test_autostart_summary_says_how_to_turn_autostart_on(
    fake_system: dict[str, object],
) -> None:
    run_key = fake_system["run_key"]
    run_key.values["OmnigentHost"] = "entry"
    run_key.approvals["OmnigentHost"] = DISABLED_IN_STARTUP_APPS

    summary = windows_service.autostart_summary()

    assert summary.startswith("Autostart: off in Windows Startup apps.")
    assert "Task Manager > Startup apps" in summary
    assert "omni host enable" in summary


def test_only_hosts_of_this_service_are_stopped_and_they_are_asked_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psutil

    from omnigent.inner import windows_process_shutdown

    def process(pid: int, *cmdline: str) -> SimpleNamespace:
        return SimpleNamespace(info={"pid": pid, "cmdline": list(cmdline) or None})

    service_host = process(1, "python.exe", "-m", windows_service.HOST_ENTRY_MODULE, "--local")
    others = [process(2, "omni.exe", "host", "--server"), process(3)]
    stopped: list[object] = []
    monkeypatch.setattr(psutil, "process_iter", lambda attrs: [service_host, *others])
    monkeypatch.setattr(windows_process_shutdown, "stop_processes", stopped.append)

    windows_service._stop_running_hosts()

    assert stopped == [[service_host]]


def test_launcher_rewrites_a_stale_logon_entry(
    fake_system: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_key = fake_system["run_key"]
    run_key.values["OmnigentHost"] = "old pythonw command"
    monkeypatch.setattr(windows_service.sys, "argv", ["launcher", "--local"])

    assert windows_service.main() == 0

    assert run_key.values == {"OmnigentHost": windows_service.logon_command(None)}
    assert fake_system["events"] == [("start", "")]


def test_launcher_never_recreates_a_removed_logon_entry(
    fake_system: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(windows_service.sys, "argv", ["launcher", "--local"])

    assert windows_service.main() == 0

    assert fake_system["run_key"].values == {}
    assert fake_system["events"] == [("start", "")]


def test_launcher_starts_the_host_when_the_stale_entry_cannot_be_rewritten(
    fake_system: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_key = fake_system["run_key"]
    run_key.values["OmnigentHost"] = "old pythonw command"

    def _deny(name: str, command: str) -> None:
        raise PermissionError("blocked by policy")

    monkeypatch.setattr(run_key, "set", _deny)
    monkeypatch.setattr(windows_service.sys, "argv", ["launcher", "--local"])

    assert windows_service.main() == 0

    assert run_key.values == {"OmnigentHost": "old pythonw command"}
    assert fake_system["events"] == [("start", "")]


def _host_command(monkeypatch: pytest.MonkeyPatch, *args: str) -> str:
    from omnigent import cli

    monkeypatch.setattr(cli, "_resolve_host_server", lambda server: server)
    monkeypatch.setattr(cli, "_ensure_databricks_server_auth", lambda *a, **k: None)
    monkeypatch.setattr(cli, "_build_host_daemon_env", lambda **k: {})
    monkeypatch.setattr(cli, "_find_daemon_record", lambda target: None)
    result = CliRunner().invoke(cli.cli, ["host", *args])
    assert result.exit_code == 0, result.output
    return result.output


@pytest.mark.parametrize("was_off", [False, True], ids=["first_time", "off_in_startup_apps"])
def test_enable_command_says_what_the_user_gets(
    fake_system: dict[str, object], monkeypatch: pytest.MonkeyPatch, was_off: bool
) -> None:
    if was_off:
        fake_system["run_key"].approvals["OmnigentHost"] = DISABLED_IN_STARTUP_APPS

    output = _host_command(monkeypatch, "enable", "--server", "https://example.com")

    assert "Omnigent now starts when you sign in to Windows" in output
    assert "Server: https://example.com" in output
    assert "omni host disable" in output
    assert ("turned off in Windows Startup apps" in output) is was_off
    assert "HKCU" not in output
    assert "service definition" not in output.lower()
    assert ("start", "https://example.com") in fake_system["events"]


def test_disable_command_removes_dead_records_and_names_no_registry_value(
    fake_system: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent import cli

    fake_system["run_key"].values["OmnigentHost"] = "entry"
    records = [SimpleNamespace(pid=1), SimpleNamespace(pid=2)]
    deleted: list[int] = []
    monkeypatch.setattr(cli, "_list_daemon_records", lambda: records)
    monkeypatch.setattr(cli, "_pid_alive", lambda pid: pid == 2)
    monkeypatch.setattr(cli, "_delete_daemon_record", lambda record: deleted.append(record.pid))

    output = _host_command(monkeypatch, "disable")

    assert fake_system["run_key"].values == {}
    assert deleted == [1]
    assert "no longer starts when you sign in" in output
    assert "HKCU" not in output


def test_host_status_wrapper_shows_autostart_on_windows_only(
    fake_system: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_key = fake_system["run_key"]
    run_key.values["OmnigentHost"] = "entry"
    run_key.approvals["OmnigentHost"] = DISABLED_IN_STARTUP_APPS
    printed_payloads: list[object] = []
    wrapped = windows_host_service._daemon_status(printed_payloads.append, None)

    wrapped([])

    assert printed_payloads == [[]]
    assert capsys.readouterr().out.startswith("Autostart: off in Windows Startup apps.")

    monkeypatch.setattr(windows_service, "is_windows", lambda: False)
    wrapped([])
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    ("stored", "approval"),
    [(b"\x02\x00\x00", b"\x02\x00\x00"), (5, None), ("text", None)],
    ids=["binary", "dword", "string"],
)
def test_only_a_binary_startup_approval_is_read_as_one(
    monkeypatch: pytest.MonkeyPatch, stored: object, approval: bytes | None
) -> None:
    class _Key:
        def __enter__(self) -> _Key:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    fake_winreg = SimpleNamespace(
        HKEY_CURRENT_USER=object(),
        OpenKey=lambda root, path: _Key(),
        QueryValueEx=lambda key, name: (stored, 0),
    )
    monkeypatch.setattr(windows_service, "_winreg", lambda: fake_winreg)

    assert windows_service.RunKey().get_approval("omnigent-host") == approval
