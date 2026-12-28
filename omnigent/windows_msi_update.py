"""Self-hosted updates for Windows installs made by the Omnigent MSI.

The MSI records its release (``HKCU\\Software\\Omnigent\\Installer``, value ``Release``) and,
when built with an update location, sets ``OMNIGENT_UPDATE_URL`` for the user. That folder
serves ``latest.json``; ``omni upgrade`` downloads the newer MSI it names, verifies size,
SHA-256 and (when ``OMNIGENT_UPDATE_SIGNER`` is set) the Authenticode signer, and starts
``msiexec``. Installs without both settings keep upstream's update path.
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import importlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent import _platform

UPDATE_URL_ENV = "OMNIGENT_UPDATE_URL"
UPDATE_SIGNER_ENV = "OMNIGENT_UPDATE_SIGNER"
REGISTRY_KEY = r"Software\Omnigent\Installer"
RELEASE_VALUE = "Release"
PRODUCT = "omnigent"
MAX_MANIFEST_BYTES = 64 * 1024
MAX_MSI_BYTES = 4 * 1024**3
_SAFE_PATH = re.compile(r"[A-Za-z0-9._+-]+(?:/[A-Za-z0-9._+-]+)*\.msi")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_THUMBPRINT = re.compile(r"[0-9A-F]{40}")


class UpdateError(Exception):
    """An update could not be checked, downloaded or verified safely."""


@dataclasses.dataclass(frozen=True)
class Manifest:
    """The validated content of ``latest.json``."""

    version: str
    msi_path: str
    sha256: str
    size: int
    commit: str


def update_base_url() -> str | None:
    """The configured HTTPS update folder, with a trailing slash, or ``None``."""
    raw = os.environ.get(UPDATE_URL_ENV, "").strip()
    if not raw:
        return None
    if not raw.lower().startswith("https://") or any(c.isspace() for c in raw):
        raise UpdateError(f"{UPDATE_URL_ENV} must be an https:// URL without spaces")
    return raw if raw.endswith("/") else raw + "/"


def installed_release() -> str | None:
    """The release the MSI recorded for this user, or ``None`` without an MSI install."""
    if sys.platform != "win32":
        return None
    # Type checks run for Linux, where winreg has no attributes; load it by name instead.
    winreg: Any = importlib.import_module("winreg")
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY) as key:
            value, kind = winreg.QueryValueEx(key, RELEASE_VALUE)
            if kind == winreg.REG_SZ and isinstance(value, str) and value.strip():
                return value.strip()
    except OSError:
        pass
    return None


def msi_managed(windows: bool) -> bool:
    """Whether updates for this install come from the MSI update folder."""
    try:
        return windows and update_base_url() is not None and installed_release() is not None
    except UpdateError:
        return False


def is_newer(candidate: str, current: str) -> bool:
    """Whether *candidate* is a strictly newer PEP 440 version than *current*."""
    from packaging.version import InvalidVersion, Version

    try:
        return Version(candidate) > Version(current)
    except InvalidVersion:
        return False


def parse_manifest(data: bytes) -> Manifest:
    """Validate ``latest.json``: data only, a relative MSI path inside the folder, a hash."""
    from packaging.version import InvalidVersion, Version

    if len(data) > MAX_MANIFEST_BYTES:
        raise UpdateError("latest.json is larger than allowed")
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise UpdateError("latest.json is not valid JSON") from exc
    if not isinstance(document, dict) or document.get("schema") != 1:
        raise UpdateError("latest.json has an unsupported schema")
    if document.get("product") != PRODUCT:
        raise UpdateError("latest.json is for another product")
    version, msi, commit = document.get("version"), document.get("msi"), document.get("commit", "")
    if not isinstance(version, str) or not isinstance(msi, dict) or not isinstance(commit, str):
        raise UpdateError("latest.json is missing version or msi")
    try:
        Version(version)
    except InvalidVersion as exc:
        raise UpdateError(f"latest.json has an invalid version: {version!r}") from exc
    path, digest, size = msi.get("path"), msi.get("sha256"), msi.get("size")
    if (
        not isinstance(path, str)
        or not _SAFE_PATH.fullmatch(path)
        or any(part in {".", ".."} for part in path.split("/"))
    ):
        raise UpdateError("latest.json names an MSI outside the update folder")
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        raise UpdateError("latest.json has an invalid sha256")
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= MAX_MSI_BYTES:
        raise UpdateError("latest.json has an invalid size")
    return Manifest(version=version, msi_path=path, sha256=digest, size=size, commit=commit)


def _client(timeout: float, transport: Any = None) -> Any:
    import httpx

    # Redirects could leave the configured host, so none are followed.
    return httpx.Client(timeout=timeout, follow_redirects=False, transport=transport)


def fetch_manifest(base: str, *, timeout: float = 5.0, transport: Any = None) -> Manifest:
    """Download and validate ``latest.json`` from the update folder."""
    import httpx

    try:
        with (
            _client(timeout, transport) as client,
            client.stream("GET", base + "latest.json") as response,
        ):
            if response.status_code != 200:
                raise UpdateError(f"latest.json returned HTTP {response.status_code}")
            data = b""
            for chunk in response.iter_bytes():
                data += chunk
                if len(data) > MAX_MANIFEST_BYTES:
                    raise UpdateError("latest.json is larger than allowed")
    except httpx.HTTPError as exc:
        raise UpdateError(f"could not read latest.json: {exc}") from exc
    return parse_manifest(data)


def download_msi(
    base: str,
    manifest: Manifest,
    destination: Path,
    *,
    timeout: float = 60.0,
    transport: Any = None,
) -> Path:
    """Download the MSI into *destination* and return it only if size and SHA-256 match."""
    import httpx

    destination.mkdir(parents=True, exist_ok=True)
    target = destination / manifest.msi_path.rsplit("/", 1)[-1]
    partial = target.with_name(target.name + ".partial")
    digest, written = hashlib.sha256(), 0
    try:
        with (
            _client(timeout, transport) as client,
            client.stream("GET", base + manifest.msi_path) as response,
        ):
            if response.status_code != 200:
                raise UpdateError(f"the MSI returned HTTP {response.status_code}")
            with partial.open("wb") as handle:
                for chunk in response.iter_bytes():
                    written += len(chunk)
                    if written > manifest.size:
                        raise UpdateError("the MSI is larger than latest.json says")
                    digest.update(chunk)
                    handle.write(chunk)
        if written != manifest.size:
            raise UpdateError("the MSI size does not match latest.json")
        if digest.hexdigest() != manifest.sha256:
            raise UpdateError("the MSI SHA-256 does not match latest.json")
        partial.replace(target)
    except httpx.HTTPError as exc:
        raise UpdateError(f"could not download the MSI: {exc}") from exc
    except OSError as exc:
        raise UpdateError(f"could not save the MSI to {destination}: {exc}") from exc
    finally:
        partial.unlink(missing_ok=True)
    return target


def verify_signer(
    path: Path, expected: str | None, run: Callable[..., Any] = subprocess.run
) -> None:
    """Require a valid Authenticode signature by *expected* (a thumbprint) when one is set."""
    if not expected:
        return
    thumbprint = expected.replace(" ", "").upper()
    if not _THUMBPRINT.fullmatch(thumbprint):
        raise UpdateError(f"{UPDATE_SIGNER_ENV} must be a 40-character certificate thumbprint")
    # The path travels in the environment: -Command would splice extra arguments into the script.
    script = (
        "$s = Get-AuthenticodeSignature -LiteralPath $env:OMNIGENT_UPDATE_MSI; "
        "[Console]::Out.Write($s.Status.ToString() + '|' + $s.SignerCertificate.Thumbprint)"
    )
    system32 = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"
    powershell = system32 / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    try:
        result = run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env={**os.environ, "OMNIGENT_UPDATE_MSI": str(path)},
        )
    except FileNotFoundError as exc:
        raise UpdateError(f"could not check the MSI signature: {powershell} is missing") from exc
    except subprocess.TimeoutExpired as exc:
        raise UpdateError("checking the MSI signature timed out") from exc
    status, _, signer = (result.stdout or "").partition("|")
    if status != "Valid" or signer.strip().upper() != thumbprint:
        raise UpdateError("the MSI is not signed by the expected publisher")


def launch_installer(path: Path, popen: Callable[..., Any] = subprocess.Popen) -> None:
    """Start ``msiexec`` for the verified MSI and return without waiting for it."""
    msiexec = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "msiexec.exe"
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    popen([str(msiexec), "/i", str(path)], close_fds=True, creationflags=flags)


def download_folder(version: str) -> Path:
    """A private per-user folder for the downloaded MSI."""
    root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return root / "Omnigent" / "updates" / re.sub(r"[^A-Za-z0-9._+-]", "_", version)


def wrap_fetch_latest_version(original: Callable[..., Any]) -> Callable[..., Any]:
    """For MSI installs, the latest release is the one ``latest.json`` names."""

    @functools.wraps(original)
    def fetch_latest_version(*args: Any, **kwargs: Any) -> str | None:
        if not msi_managed(_platform.IS_WINDOWS):
            return original(*args, **kwargs)
        base = update_base_url()
        assert base is not None
        try:
            return fetch_manifest(base, timeout=float(kwargs.get("timeout", 5.0))).version
        except UpdateError:
            return None

    return fetch_latest_version


def wrap_read_installed_wheel_info(original: Callable[..., Any]) -> Callable[..., Any]:
    """For MSI installs, compare against the MSI release, not the unchanged wheel version."""

    @functools.wraps(original)
    def read_installed_wheel_info(*args: Any, **kwargs: Any) -> Any:
        info = original(*args, **kwargs)
        if info is None or not msi_managed(_platform.IS_WINDOWS):
            return info
        release = installed_release()
        return dataclasses.replace(info, package_version=release) if release else info

    return read_installed_wheel_info


def wrap_upgrade_callback(module: Any, original: Callable[..., Any]) -> Callable[..., Any]:
    """``omni upgrade`` for MSI installs: verify and start the newer MSI."""

    @functools.wraps(original)
    def upgrade(*args: Any, **kwargs: Any) -> Any:
        from omnigent._platform import IS_WINDOWS

        nightly, target = kwargs.get("nightly"), kwargs.get("target_version")
        if (
            args
            or nightly
            or target
            or not msi_managed(bool(getattr(module, "IS_WINDOWS", IS_WINDOWS)))
        ):
            return original(*args, **kwargs)
        return run_msi_upgrade(
            module,
            check_only=bool(kwargs.get("check_only")),
            force=bool(kwargs.get("force")),
            dry_run=bool(kwargs.get("dry_run")),
        )

    return upgrade


def _live_hosts(module: Any) -> list[Any]:
    return [
        record
        for record in module._list_daemon_records()
        if module._pid_is_recorded_daemon(record)
    ]


def _host_command(module: Any, record: Any) -> str:
    target = f" --server {record.server_url}" if record.server_url else ""
    return f"{module.cli_invocation()} host{target}"


def refuse_inside_a_host(module: Any) -> None:
    """Stop before anything else does: a program cannot stop the host it runs in."""
    import psutil

    above = {process.pid for process in psutil.Process().parents()}
    for record in _live_hosts(module):
        if record.pid in above:
            raise module.click.ClickException(
                f"This terminal belongs to the host for {module._host_display_url(record.target)},"
                " which the update has to stop. Run the upgrade from a terminal of your own."
            )


def wait_for_turns(module: Any, record: Any) -> None:
    """Let the running turns of the host in *record* finish."""
    module._wait_for_running_sessions(
        lambda: module._count_running_daemon_sessions(record),
        force_hint="re-run with --force to stop them now",
    )


def stop_hosts(module: Any, *, force: bool) -> None:
    """Stop the hosts of other servers too: they run from the folder the MSI replaces.

    :raises click.ClickException: When a host does not exit; the installer is not started.
    """
    for record in _live_hosts(module):
        if not force:
            wait_for_turns(module, record)
        module._record_daemon_stop_requested(record, reason="upgrade", force=force)
        module._terminate_daemon(record, force=force)
        module.click.echo(
            f"Stopped the host for {module._host_display_url(record.target)}. Start it again "
            f"after the update: {_host_command(module, record)}"
        )


def start_hosts_again(module: Any, hosts: list[Any]) -> None:
    """Start those of *hosts* that were stopped for an update that did not start."""
    for record in hosts:
        if module._pid_is_recorded_daemon(record):
            continue
        name = module._host_display_url(record.target)
        try:
            module._ensure_host_daemon(record.server_url)
            started = module._find_daemon_record(record.target)
        except (module.click.ClickException, OSError):
            started = None
        if started is not None and module._pid_is_recorded_daemon(started):
            module.click.echo(f"Started the host for {name} again.")
        else:
            module.click.echo(
                f"The host for {name} is stopped. Start it: {_host_command(module, record)}"
            )


def run_msi_upgrade(module: Any, *, check_only: bool, force: bool, dry_run: bool) -> None:
    """Check ``latest.json``; unless only checking, download, verify and start the MSI."""
    click = module.click
    base, current = update_base_url(), installed_release()
    assert base is not None and current is not None
    try:
        manifest = fetch_manifest(base, timeout=15.0)
    except UpdateError as exc:
        raise click.ClickException(f"Couldn't check for a newer Omnigent release: {exc}") from exc
    if not is_newer(manifest.version, current):
        click.echo(f"Omnigent is up to date ({current}).")
        return
    click.echo(f"A new release is available: {current} -> {manifest.version}.")
    if check_only:
        raise SystemExit(1)
    if dry_run:
        click.echo(f"Would download and verify {base}{manifest.msi_path}, then run msiexec.")
        return
    refuse_inside_a_host(module)
    try:
        path = download_msi(base, manifest, download_folder(manifest.version))
        verify_signer(path, os.environ.get(UPDATE_SIGNER_ENV))
    except UpdateError as exc:
        raise click.ClickException(f"The update was not installed: {exc}") from exc
    if not os.environ.get(UPDATE_SIGNER_ENV):
        click.echo(
            "Warning: the installer is not signature-checked; its SHA-256 matched latest.json."
        )
    hosts = _live_hosts(module)
    if not force:
        # Before the first one stops, so that a Ctrl-C while waiting leaves all of them running.
        for record in hosts:
            wait_for_turns(module, record)
    try:
        module._drain_and_stop_local_server(force=force)
        stop_hosts(module, force=force)
        launch_installer(path)
    except BaseException as exc:
        start_hosts_again(module, hosts)
        if isinstance(exc, OSError):
            raise click.ClickException(
                f"The update did not start: {exc}. Omnigent {current} is still installed."
            ) from exc
        raise
    click.echo(
        f"Started the Omnigent {manifest.version} installer. Finish it to complete the upgrade; "
        "it closes the desktop app and replaces the CLI."
    )
