"""Tests for the Windows logon autostart backend, using a fake Run key."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from omnigent._fork import windows_host_service
from omnigent.host import service, windows_service


class FakeRunKey:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def set(self, name: str, command: str) -> None:
        self.values[name] = command

    def delete(self, name: str) -> None:
        self.values.pop(name, None)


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
