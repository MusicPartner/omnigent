"""Fork behaviour for harness CLI install, discovery and readiness probes.

Registered through ``omnigent/_fork/windows_harness_cli.py``. Two concerns:

- Windows machines: install a CLI with the vendor's PowerShell installer
  instead of ``bash -c "curl ... | bash"``, skip a CLI that is already usable,
  and find CLIs in the folders vendor installers and npm write to (a running
  host cannot see PATH changes an installer makes).
- Readiness probes on every platform: a per-CLI timeout override, offline mode
  for version-manager shims, and Windows "command not recognized" detection.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from omnigent import _platform

_logger = logging.getLogger(__name__)

# Vendor PowerShell installers by CLI binary name; CLIs without a verified Windows
# installer (Cursor, Kiro, Devin, Kimi, Antigravity) are omitted. Sources: Claude Code
# setup docs (code.claude.com/docs/en/setup) and the Hermes Agent README. OpenCode's
# npm installer is built by ``_opencode_windows_install_script``.
_WINDOWS_INSTALL_SCRIPTS: dict[str, str] = {
    "claude": "irm https://claude.ai/install.ps1 | iex",
    "hermes": "irm https://hermes-agent.nousresearch.com/install.ps1 | iex",
}

_POWERSHELL_PREFIX = (
    "powershell.exe",
    "-NoProfile",
    "-NonInteractive",
    "-ExecutionPolicy",
    "Bypass",
    "-Command",
)

_PATHEXT_FALLBACK = ".COM;.EXE;.BAT;.CMD"


def _opencode_windows_install_script() -> str:
    """PowerShell form of the upstream OpenCode ``bash -c`` installer.

    A bare ``bash`` on Windows resolves through the System32 search before
    ``PATH``, so the upstream script ran under the WSL launcher: it hung, or
    installed OpenCode inside the WSL distribution where the host cannot run it.
    This keeps the same refusal when OpenCode 1.x (``opencode-ai``) owns the
    global ``opencode`` binary, then installs the pinned package with the
    Windows npm. Without npm, ``npm ls`` fails like "not installed" and the
    install would then fail without a reason, so the script names it first.
    """
    from omnigent.onboarding import harness_install

    prefix = harness_install._INSTALLER_REASON_PREFIX
    refusal = (
        f"{prefix}OpenCode 1.x (opencode-ai) is installed "
        "and owns the global 'opencode' binary. Omnigent does not remove packages; run "
        "'npm rm -g opencode-ai' yourself, then rerun setup."
    )
    return (
        "if (-not (Get-Command npm -ErrorAction SilentlyContinue)) "
        f'{{ [Console]::Error.WriteLine("{prefix}npm is not available"); exit 1 }}; '
        "npm ls -g opencode-ai --depth=0 *> $null; "
        f'if ($LASTEXITCODE -eq 0) {{ [Console]::Error.WriteLine("{refusal}"); exit 1 }}; '
        f"npm install -g {harness_install._OPENCODE_PACKAGE}; exit $LASTEXITCODE"
    )


def windows_installer_argv(binary: str) -> list[str] | None:
    """Return the PowerShell installer argv for *binary*, or ``None`` if it has none."""
    script = _WINDOWS_INSTALL_SCRIPTS.get(binary)
    if script is None and binary == "opencode":
        script = _opencode_windows_install_script()
    if script is None:
        return None
    return [*_POWERSHELL_PREFIX, script]


def wrap_harness_install_command(original: Callable[[str], list[str]], module: Any):
    """Use the vendor PowerShell installer on Windows for a curl-installer spec."""

    def harness_install_command(key: str) -> list[str]:
        argv = original(key)
        if not _platform.IS_WINDOWS or argv[:2] != ["bash", "-c"]:
            return argv
        spec = module.harness_install_spec(key)
        native = windows_installer_argv(spec.binary) if spec is not None else None
        return native if native is not None else argv

    return harness_install_command


def wrap_try_install_harness_cli(original: Callable[..., Any], module: Any):
    """On Windows, skip the installer when the CLI is already usable (not for an update)."""
    from omnigent.onboarding import fork_copilot_install

    def try_install_harness_cli(key: str, **kwargs: Any) -> Any:
        if key == fork_copilot_install.COPILOT_SDK_KEY:
            return fork_copilot_install.install_copilot_sdk_for_host()
        # An update (previous_version given) must run the installer on a working CLI.
        if _platform.IS_WINDOWS and kwargs.get("previous_version") is None:
            spec = module.harness_install_spec(key)
            installable = spec is not None and (spec.package or spec.install_command)
            if installable and module.harness_cli_installed(key):
                return module.HarnessInstallResult(True, None)
        return original(key, **kwargs)

    return try_install_harness_cli


def windows_cli_dirs(environ: Mapping[str, str], home: Path) -> tuple[Path, ...]:
    """Folders vendor installers and npm put CLIs in on Windows.

    - ``~\\.local\\bin``: Claude Code native installer.
    - ``%APPDATA%\\npm``: npm global prefix (Codex, Pi, Qwen, OpenCode).
    - ``%LOCALAPPDATA%\\hermes`` and its ``bin``: Hermes Agent installer.
    - ``%LOCALAPPDATA%\\Microsoft\\WinGet\\Links``: winget (the Copilot CLI).
    """
    dirs = [home / ".local" / "bin"]
    appdata = environ.get("APPDATA")
    if appdata:
        dirs.append(Path(appdata) / "npm")
    local = environ.get("LOCALAPPDATA")
    if local:
        dirs.extend(
            [
                Path(local) / "hermes" / "bin",
                Path(local) / "hermes",
                Path(local) / "Microsoft" / "WinGet" / "Links",
            ]
        )
    return tuple(dirs)


def wrap_cli_fallback_dirs(original: Callable[[], tuple[Path, ...]], module: Any):
    """Append the Windows install folders to the fallback ladder."""

    def _cli_fallback_dirs() -> tuple[Path, ...]:
        dirs = original()
        if not _platform.IS_WINDOWS:
            return dirs
        extra = windows_cli_dirs(os.environ, Path.home())
        return (*dirs, *(d for d in extra if d not in dirs))

    return _cli_fallback_dirs


def _pathext() -> tuple[str, ...]:
    raw = os.environ.get("PATHEXT") or _PATHEXT_FALLBACK
    return tuple(e.lower() for e in raw.split(";") if e)


def _with_executable_extension(directory: Path, name: str) -> str | None:
    for ext in _pathext():
        candidate = directory / f"{name}{ext}"
        if candidate.is_file():
            return str(candidate)
    return None


def wrap_resolve_cli_binary(original: Callable[..., str | None], module: Any):
    """On Windows, resolve fallback-folder hits to the runnable ``.exe``/``.cmd``.

    The upstream ladder joins the bare name, which finds npm's extensionless
    shell shim (not runnable by CreateProcess) or nothing for ``claude.exe``.
    """

    def resolve_cli_binary(name: str, **kwargs: Any) -> str | None:
        found = original(name, **kwargs)
        if not _platform.IS_WINDOWS:
            return found
        if found is None:
            for directory in module._cli_fallback_dirs():
                hit = _with_executable_extension(directory, name)
                if hit is not None:
                    return hit
            return None
        path = Path(found)
        if path.suffix.lower() in _pathext():
            return found
        return _with_executable_extension(path.parent, path.name) or found

    return resolve_cli_binary


# Windows cmd.exe exit code for "command not found".
_CMD_NOT_RECOGNIZED_EXIT = 9009
_NOT_RECOGNIZED_TEXT = "is not recognized as an internal or external command"


def is_command_not_recognized(returncode: int, output: str) -> bool:
    """Return whether a probe's result means the command does not exist on Windows.

    Exit 9009 is language independent; the English message covers launchers
    that fold the failure into another exit code.
    """
    return returncode == _CMD_NOT_RECOGNIZED_EXIT or _NOT_RECOGNIZED_TEXT in output.lower()


def probe_timeout_env_name(argv0: str) -> str:
    """Return ``OMNIGENT_<CLI>_PROBE_TIMEOUT_S`` for a probe command, e.g. ``claude``."""
    stem = re.sub(r"[^A-Za-z0-9]+", "_", Path(argv0).stem).strip("_").upper()
    return f"OMNIGENT_{stem}_PROBE_TIMEOUT_S"


def probe_timeout(argv0: str, default: float | None, environ: Mapping[str, str]) -> float | None:
    """Return the env override for a CLI's probe timeout, else *default*."""
    name = probe_timeout_env_name(argv0)
    raw = environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = 0.0
    if value <= 0:
        _logger.warning("%s=%r is not a positive number of seconds; ignoring it", name, raw)
        return default
    return value


def _as_text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value if isinstance(value, str) else ""


def wrap_run_isolated(original: Callable[..., Any], module: Any):
    """Apply probe hygiene to the harness CLI probes that use ``run_isolated``."""

    def run_isolated(args: Any, *, timeout: float | None = None, **kwargs: Any) -> Any:
        argv0 = str(args[0])
        timeout = probe_timeout(argv0, timeout, os.environ)
        # A mise shim would otherwise download the tool during a background probe.
        env = dict(kwargs.get("env") or os.environ)
        env.setdefault("MISE_OFFLINE", "1")
        kwargs["env"] = env
        result = original(args, timeout=timeout, **kwargs)
        if _platform.IS_WINDOWS and result.returncode != 0:
            output = _as_text(result.stdout) + _as_text(result.stderr)
            if is_command_not_recognized(result.returncode, output):
                _logger.warning("%s is not recognized by the shell; treating it as missing", argv0)
                raise FileNotFoundError(f"{argv0} is not recognized as a command")
        return result

    return run_isolated
