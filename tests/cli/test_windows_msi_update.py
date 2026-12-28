"""Self-hosted MSI updates: manifest validation, verified download and the update seams."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent import windows_msi_update as msi

_BASE = "https://updates.example.com/omnigent/"
_PAYLOAD = b"MSI-PAYLOAD" * 100


def _manifest(**overrides: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "schema": 1,
        "product": "omnigent",
        "version": "0.24.0+win.20261203",
        "commit": "0" * 40,
        "msi": {
            "path": "releases/0.24.0+win.20261203/Omnigent-0.24.0+win.20261203-setup.msi",
            "sha256": hashlib.sha256(_PAYLOAD).hexdigest(),
            "size": len(_PAYLOAD),
        },
    }
    document.update(overrides)
    return document


def _transport(routes: dict[str, tuple[int, bytes]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        status, body = routes.get(str(request.url), (404, b""))
        return httpx.Response(status, content=body)

    return httpx.MockTransport(handler)


@pytest.mark.parametrize(
    ("newer", "older"),
    [
        ("0.24.0+win.20261203", "0.24.0+win.20261202"),
        ("0.24.0+win.20261203.2", "0.24.0+win.20261203"),
        ("0.24.0+win.20270105", "0.24.0+win.20261231"),
        ("0.25.0+win.20261201", "0.24.0+win.20261231"),
        ("0.24.0+win.20261203", "0.24.0"),
    ],
)
def test_release_numbers_sort_by_version_then_build_date(newer: str, older: str) -> None:
    assert msi.is_newer(newer, older)
    assert not msi.is_newer(older, newer)
    assert not msi.is_newer(newer, newer)


def test_valid_manifest_is_parsed() -> None:
    manifest = msi.parse_manifest(json.dumps(_manifest()).encode())
    assert manifest.version == "0.24.0+win.20261203"
    assert manifest.msi_path.endswith(".msi")
    assert manifest.size == len(_PAYLOAD)


@pytest.mark.parametrize(
    "path",
    [
        "../Omnigent.msi",
        "releases/../../Omnigent.msi",
        "https://elsewhere.example.com/Omnigent.msi",
        "/releases/Omnigent.msi",
        "releases\\Omnigent.msi",
        "releases//Omnigent.msi",
        "releases/Omnigent.exe",
        "\\\\server\\share\\Omnigent.msi",
    ],
)
def test_manifest_paths_outside_the_folder_are_rejected(path: str) -> None:
    document = _manifest()
    document["msi"]["path"] = path
    with pytest.raises(msi.UpdateError, match="outside the update folder"):
        msi.parse_manifest(json.dumps(document).encode())


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"schema": 2}, "schema"),
        ({"product": "other"}, "another product"),
        ({"version": "not a version"}, "invalid version"),
        ({"msi": {"path": "a.msi", "sha256": "abc", "size": 1}}, "sha256"),
        ({"msi": {"path": "a.msi", "sha256": "0" * 64, "size": 0}}, "size"),
        ({"msi": {"path": "a.msi", "sha256": "0" * 64, "size": True}}, "size"),
    ],
)
def test_invalid_manifests_are_rejected(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(msi.UpdateError, match=message):
        msi.parse_manifest(json.dumps(_manifest(**overrides)).encode())


def test_oversized_manifest_is_rejected() -> None:
    with pytest.raises(msi.UpdateError, match="larger than allowed"):
        msi.parse_manifest(b" " * (msi.MAX_MANIFEST_BYTES + 1))


@pytest.mark.parametrize("url", ["http://updates.example.com/", "file:///C:/updates/", "ftp://x/"])
def test_update_url_must_be_https(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(msi.UPDATE_URL_ENV, url)
    with pytest.raises(msi.UpdateError, match="https"):
        msi.update_base_url()
    assert msi.msi_managed(True) is False


def test_update_url_gains_a_trailing_slash(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(msi.UPDATE_URL_ENV, "https://updates.example.com/omnigent")
    assert msi.update_base_url() == "https://updates.example.com/omnigent/"


def test_msi_managed_needs_windows_url_and_release(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(msi.UPDATE_URL_ENV, _BASE)
    monkeypatch.setattr(msi, "installed_release", lambda: "0.24.0+win.20261202")
    assert msi.msi_managed(True) is True
    assert msi.msi_managed(False) is False
    monkeypatch.setattr(msi, "installed_release", lambda: None)
    assert msi.msi_managed(True) is False


def test_fetch_manifest_refuses_redirects_and_errors() -> None:
    routes = {_BASE + "latest.json": (302, b"")}
    with pytest.raises(msi.UpdateError, match="HTTP 302"):
        msi.fetch_manifest(_BASE, transport=_transport(routes))


def test_download_returns_only_a_verified_msi(tmp_path: Path) -> None:
    manifest = msi.parse_manifest(json.dumps(_manifest()).encode())
    routes = {_BASE + manifest.msi_path: (200, _PAYLOAD)}
    path = msi.download_msi(_BASE, manifest, tmp_path, transport=_transport(routes))
    assert path.read_bytes() == _PAYLOAD
    assert sorted(p.name for p in tmp_path.iterdir()) == [path.name]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (_PAYLOAD[:-1] + b"X", "SHA-256"),
        (_PAYLOAD[:-1], "size"),
        (_PAYLOAD + b"extra", "larger"),
    ],
)
def test_tampered_downloads_are_refused_and_removed(
    body: bytes, message: str, tmp_path: Path
) -> None:
    manifest = msi.parse_manifest(json.dumps(_manifest()).encode())
    routes = {_BASE + manifest.msi_path: (200, body)}
    with pytest.raises(msi.UpdateError, match=message):
        msi.download_msi(_BASE, manifest, tmp_path, transport=_transport(routes))
    assert list(tmp_path.iterdir()) == []


def test_signer_check_requires_the_expected_thumbprint(tmp_path: Path) -> None:
    expected = "AB" * 20
    calls: list[dict[str, Any]] = []

    def run(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        calls.append({"argv": argv, "env": kwargs["env"]})
        return SimpleNamespace(stdout="Valid|" + "CD" * 20)

    with pytest.raises(msi.UpdateError, match="expected publisher"):
        msi.verify_signer(tmp_path / "a b.msi", expected, run=run)
    # The path travels in the environment, never inside the PowerShell script text.
    assert str(tmp_path / "a b.msi") not in " ".join(calls[0]["argv"])
    assert calls[0]["env"]["OMNIGENT_UPDATE_MSI"] == str(tmp_path / "a b.msi")

    msi.verify_signer(
        tmp_path / "a.msi",
        expected,
        run=lambda *a, **k: SimpleNamespace(stdout="Valid|" + expected),
    )
    msi.verify_signer(tmp_path / "a.msi", None, run=run)  # no signer configured: nothing to check


def test_fetch_latest_version_wrapper_reads_latest_json_only_for_msi_installs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", True)
    wrapped = msi.wrap_fetch_latest_version(lambda *a, **k: "upstream")
    monkeypatch.setenv(msi.UPDATE_URL_ENV, _BASE)
    monkeypatch.setattr(msi, "installed_release", lambda: "0.24.0+win.20261202")
    monkeypatch.setattr(
        msi,
        "fetch_manifest",
        lambda base, timeout: msi.parse_manifest(json.dumps(_manifest()).encode()),
    )
    assert wrapped(timeout=3.0) == "0.24.0+win.20261203"
    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", False)
    assert wrapped(timeout=3.0) == "upstream"


def test_installed_info_reports_the_msi_release(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent.update_check import _InstalledWheelInfo

    info = _InstalledWheelInfo(
        install_time_epoch=0.0,
        installer="uv",
        vcs_url=None,
        commit_sha=None,
        is_editable=False,
        package_version="0.24.0",
        detected_installer="uv",
    )
    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", True)
    wrapped = msi.wrap_read_installed_wheel_info(lambda: info)
    monkeypatch.setenv(msi.UPDATE_URL_ENV, _BASE)
    monkeypatch.setattr(msi, "installed_release", lambda: "0.24.0+win.20261202")
    assert wrapped().package_version == "0.24.0+win.20261202"
    monkeypatch.delenv(msi.UPDATE_URL_ENV)
    assert wrapped().package_version == "0.24.0"


def _cli_module(echoes: list[str]) -> SimpleNamespace:
    class ClickException(Exception):
        pass

    click = SimpleNamespace(echo=echoes.append, ClickException=ClickException)
    return SimpleNamespace(
        IS_WINDOWS=True,
        click=click,
        _drain_and_stop_local_server=lambda force: echoes.append(f"drain force={force}"),
        _list_daemon_records=list,
    )


def _msi_install(monkeypatch: pytest.MonkeyPatch, current: str) -> None:
    monkeypatch.setenv(msi.UPDATE_URL_ENV, _BASE)
    monkeypatch.delenv(msi.UPDATE_SIGNER_ENV, raising=False)
    monkeypatch.setattr(msi, "installed_release", lambda: current)
    monkeypatch.setattr(
        msi,
        "fetch_manifest",
        lambda base, timeout: msi.parse_manifest(json.dumps(_manifest()).encode()),
    )


def test_upgrade_starts_the_verified_msi(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    echoes: list[str] = []
    launched: list[Path] = []
    _msi_install(monkeypatch, "0.24.0+win.20261202")
    monkeypatch.setattr(msi, "download_folder", lambda version: tmp_path)
    monkeypatch.setattr(msi, "download_msi", lambda base, manifest, dest: dest / "verified.msi")
    monkeypatch.setattr(msi, "launch_installer", launched.append)
    upgrade = msi.wrap_upgrade_callback(
        _cli_module(echoes), lambda **k: pytest.fail("upstream path used")
    )

    upgrade(
        check_only=False,
        force=True,
        pre=False,
        nightly=False,
        extra_overrides=(),
        target_version=None,
        dry_run=False,
    )

    assert launched == [tmp_path / "verified.msi"]
    assert "drain force=True" in echoes
    assert any("not signature-checked" in line for line in echoes)


def _running_host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """One host of a central server and one stale record; returns what happens, in order."""
    from omnigent import cli

    def record(pid: int, server: str) -> cli._HostDaemonRecord:
        return cli._HostDaemonRecord(
            pid=pid, target=server, mode="server", server_url=server, log_path="", started_at=1
        )

    events: list[str] = []
    records = [record(11, "https://server.example.com"), record(12, "https://old.example.com")]
    _msi_install(monkeypatch, "0.24.0+win.20261202")
    monkeypatch.setattr(msi, "download_folder", lambda version: tmp_path)
    monkeypatch.setattr(msi, "download_msi", lambda base, manifest, dest: dest / "verified.msi")
    monkeypatch.setattr(msi, "launch_installer", lambda path: events.append("installer"))
    monkeypatch.setattr(cli, "_drain_and_stop_local_server", lambda force: None)
    monkeypatch.setattr(cli, "_list_daemon_records", lambda: records)
    monkeypatch.setattr(cli, "_record_daemon_stop_requested", lambda record, **_options: None)
    monkeypatch.setattr(cli, "_count_running_daemon_sessions", lambda record: 0)
    stopped: set[int] = set()

    def stop(record: cli._HostDaemonRecord, *, force: bool) -> None:
        events.append(f"stop {record.pid}")
        stopped.add(record.pid)

    def start(server: str | None) -> bool:
        events.append(f"start {server}")
        stopped.clear()
        return False

    monkeypatch.setattr(
        cli,
        "_pid_is_recorded_daemon",
        lambda record: record.pid == 11 and record.pid not in stopped,
    )
    monkeypatch.setattr(cli, "_terminate_daemon", stop)
    monkeypatch.setattr(cli, "_ensure_host_daemon", start)
    monkeypatch.setattr(cli, "_find_daemon_record", lambda target: records[0])
    return events


@pytest.mark.parametrize(("force", "waits"), [(False, True), (True, False)])
def test_the_running_turns_of_every_host_finish_first(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    force: bool,
    waits: bool,
) -> None:
    from omnigent import cli

    events = _running_host(monkeypatch, tmp_path)
    running = [2, 1, 0, 0]

    def count(record: cli._HostDaemonRecord) -> int:
        events.append(f"count {record.pid}")
        return running.pop(0)

    monkeypatch.setattr(cli, "_count_running_daemon_sessions", count)
    monkeypatch.setattr(cli, "_UPGRADE_DRAIN_POLL_S", 0)
    monkeypatch.setattr(
        cli, "_drain_and_stop_local_server", lambda force: events.append("stop local")
    )
    msi.run_msi_upgrade(cli, check_only=False, force=force, dry_run=False)
    counted = ["count 11"]
    assert events == [
        *(counted * 3 if waits else []),
        "stop local",
        *(counted if waits else []),
        "stop 11",
        "installer",
    ]
    assert ("Waiting for 2 running session(s)" in capsys.readouterr().out) is waits


def test_hosts_start_again_when_the_installer_does_not(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from omnigent import cli

    def blocked(_path: Path) -> None:
        raise PermissionError("msiexec is blocked")

    events = _running_host(monkeypatch, tmp_path)
    monkeypatch.setattr(msi, "launch_installer", blocked)
    with pytest.raises(cli.click.ClickException, match="did not start: msiexec is blocked"):
        msi.run_msi_upgrade(cli, check_only=False, force=False, dry_run=False)
    assert events == ["stop 11", "start https://server.example.com"]
    assert "Started the host for" in capsys.readouterr().out


def test_a_host_that_cannot_start_again_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from omnigent import cli

    def fails(_server: str | None) -> bool:
        raise cli.click.ClickException("no")

    def cancelled(_path: Path) -> None:
        raise KeyboardInterrupt

    _running_host(monkeypatch, tmp_path)
    monkeypatch.setattr(msi, "launch_installer", cancelled)
    monkeypatch.setattr(cli, "_ensure_host_daemon", fails)
    with pytest.raises(KeyboardInterrupt):
        msi.run_msi_upgrade(cli, check_only=False, force=False, dry_run=False)
    printed = capsys.readouterr().out
    assert "is stopped. Start it: " in printed
    assert printed.endswith("host --server https://server.example.com\n")


def test_an_upgrade_from_a_terminal_of_the_host_stops_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnigent import cli

    events = _running_host(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "psutil.Process", lambda: SimpleNamespace(parents=lambda: [SimpleNamespace(pid=11)])
    )
    monkeypatch.setattr(msi, "download_msi", lambda *_args: pytest.fail("must not download"))
    for force in (False, True):
        with pytest.raises(cli.click.ClickException, match="from a terminal of your own"):
            msi.run_msi_upgrade(cli, check_only=False, force=force, dry_run=False)
    assert events == []


def test_the_hosts_of_other_servers_stop_before_the_installer_starts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from omnigent import cli

    events = _running_host(monkeypatch, tmp_path)
    msi.run_msi_upgrade(cli, check_only=False, force=False, dry_run=False)
    assert events == ["stop 11", "installer"]
    assert "host --server https://server.example.com\n" in capsys.readouterr().out


def test_a_host_that_does_not_stop_keeps_the_installer_from_starting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnigent import cli

    def stays(_record: object, *, force: bool) -> None:
        raise cli.click.ClickException("did not exit; retry with --force.")

    events = _running_host(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "_terminate_daemon", stays)
    with pytest.raises(cli.click.ClickException, match="did not exit"):
        msi.run_msi_upgrade(cli, check_only=False, force=False, dry_run=False)
    assert events == []


def test_upgrade_check_only_exits_one_and_up_to_date_does_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    echoes: list[str] = []
    upgrade = msi.wrap_upgrade_callback(
        _cli_module(echoes), lambda **k: pytest.fail("upstream path used")
    )
    params = {
        "force": False,
        "pre": False,
        "nightly": False,
        "extra_overrides": (),
        "target_version": None,
        "dry_run": False,
    }

    _msi_install(monkeypatch, "0.24.0+win.20261202")
    with pytest.raises(SystemExit) as exit_info:
        upgrade(check_only=True, **params)
    assert exit_info.value.code == 1

    _msi_install(monkeypatch, "0.24.0+win.20261203")
    monkeypatch.setattr(msi, "launch_installer", lambda path: pytest.fail("must not install"))
    upgrade(check_only=False, **params)
    assert echoes[-1] == "Omnigent is up to date (0.24.0+win.20261203)."


def test_upgrade_keeps_upstream_path_without_msi_install(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(msi.UPDATE_URL_ENV, raising=False)
    calls: list[dict[str, Any]] = []
    upgrade = msi.wrap_upgrade_callback(_cli_module([]), lambda **k: calls.append(k))
    upgrade(
        check_only=True,
        force=False,
        pre=False,
        nightly=False,
        extra_overrides=(),
        target_version=None,
        dry_run=False,
    )
    assert len(calls) == 1


def test_download_turns_a_disk_error_into_an_update_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = msi.parse_manifest(json.dumps(_manifest()).encode())
    routes = {_BASE + manifest.msi_path: (200, _PAYLOAD)}

    def deny(self: Path, *args: Any, **kwargs: Any) -> Any:
        raise PermissionError("disk full")

    monkeypatch.setattr(Path, "open", deny)
    with pytest.raises(msi.UpdateError, match="could not save the MSI"):
        msi.download_msi(_BASE, manifest, tmp_path, transport=_transport(routes))


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (FileNotFoundError("powershell.exe"), "is missing"),
        (subprocess.TimeoutExpired("powershell", 60), "timed out"),
    ],
)
def test_signer_check_turns_launch_failures_into_update_errors(
    error: Exception, message: str, tmp_path: Path
) -> None:
    def run(*args: Any, **kwargs: Any) -> Any:
        raise error

    with pytest.raises(msi.UpdateError, match=message):
        msi.verify_signer(tmp_path / "a.msi", "AB" * 20, run=run)
