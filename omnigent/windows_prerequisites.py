"""Windows fork feature: check and install the tools Omnigent needs, as the user.

The MSI cannot run installers (Windows Installer custom actions see the machine PATH), so
Omnigent checks and fixes prerequisites itself, with the invoking user's PATH.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from omnigent.terminals.psmux import MIN_PSMUX_VERSION, read_psmux_version

OK = "ok"
MISSING = "missing"
OUTDATED = "outdated"
UNKNOWN = "unknown"

FIX_TIMEOUT_S = 900
_OUTPUT_TAIL_CHARS = 2000
_WINGET_FLAGS = (
    "-e",
    "--accept-package-agreements",
    "--accept-source-agreements",
    "--disable-interactivity",
)
_WINGET_MISSING_HINT = "install winget (App Installer) from the Microsoft Store"
_PSMUX_ID = "marlocarlo.psmux"
_COPILOT_ID = "GitHub.Copilot"
_CLAUDE_ID = "Anthropic.ClaudeCode"
_PSMUX_PROCESS_NAMES = frozenset({"psmux", "psmux.exe"})
CLOSE_SESSIONS_MESSAGE = "close Omnigent sessions first (psmux servers are still running)"


@dataclass(frozen=True)
class PrerequisiteStatus:
    """The detected state of one prerequisite."""

    key: str
    name: str
    required: bool
    state: str
    detected: str | None
    minimum: str | None
    fix_argv: tuple[str, ...] | None
    hint: str

    @property
    def needs_attention(self) -> bool:
        return self.state in (MISSING, OUTDATED)

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["fix_argv"] = list(self.fix_argv) if self.fix_argv else None
        return data


@dataclass(frozen=True)
class FixResult:
    """Outcome of :func:`fix_prerequisite`."""

    key: str
    success: bool
    message: str
    output_tail: str
    status: PrerequisiteStatus


def _format_version(version: tuple[int, ...] | None) -> str | None:
    return None if version is None else ".".join(map(str, version))


_NO_CWD_SEARCH = "NoDefaultCurrentDirectoryInExePath"


def _which(name: str) -> str | None:
    """Resolve *name* on PATH only; Windows otherwise searches the current directory first."""
    found = shutil.which(name)
    if found is None:
        return None
    cwd = os.path.normcase(os.path.realpath(os.getcwd()))
    if os.path.normcase(os.path.realpath(os.path.dirname(found) or ".")) != cwd:
        return found
    on_path = any(
        entry and os.path.normcase(os.path.realpath(entry)) == cwd
        for entry in os.environ.get("PATH", "").split(os.pathsep)
    )
    if on_path:
        return found
    # Search PATH again without the current directory, so a real install is still found.
    previous = os.environ.get(_NO_CWD_SEARCH)
    os.environ[_NO_CWD_SEARCH] = "1"
    try:
        found = shutil.which(name)
    finally:
        if previous is None:
            os.environ.pop(_NO_CWD_SEARCH, None)
        else:
            os.environ[_NO_CWD_SEARCH] = previous
    if found and os.path.normcase(os.path.realpath(os.path.dirname(found))) == cwd:
        return None
    return found


def winget_available() -> bool:
    return _which("winget") is not None


def winget_argv(action: str, package_id: str) -> tuple[str, ...]:
    """Build a non-interactive ``winget install`` or ``winget upgrade`` argv."""
    return ("winget", action, "--id", package_id, *_WINGET_FLAGS)


def _winget_fix(
    state: str, package_id: str, *, has_winget: bool
) -> tuple[tuple[str, ...] | None, str]:
    if not has_winget:
        return None, _WINGET_MISSING_HINT
    action = "upgrade" if state == OUTDATED else "install"
    argv = winget_argv(action, package_id)
    return argv, " ".join(argv)


def _status(
    key: str,
    name: str,
    required: bool,
    state: str,
    detected: str | None,
    minimum: str | None,
    fix: tuple[tuple[str, ...] | None, str],
) -> PrerequisiteStatus:
    argv, hint = fix
    if state in (OK, UNKNOWN):
        argv, hint = None, ""
    return PrerequisiteStatus(key, name, required, state, detected, minimum, argv, hint)


def _check_winget() -> PrerequisiteStatus:
    present = winget_available()
    return _status(
        "winget",
        "winget",
        False,
        OK if present else MISSING,
        None,
        None,
        (None, _WINGET_MISSING_HINT),
    )


def _check_psmux() -> PrerequisiteStatus:
    minimum = _format_version(MIN_PSMUX_VERSION)

    def fix_for(state: str) -> tuple[tuple[str, ...] | None, str]:
        return _winget_fix(state, _PSMUX_ID, has_winget=winget_available())

    try:
        version = read_psmux_version()
    except FileNotFoundError:
        return _status("psmux", "psmux", True, MISSING, None, minimum, fix_for(MISSING))
    except (OSError, subprocess.TimeoutExpired):
        return _status("psmux", "psmux", True, UNKNOWN, None, minimum, (None, ""))
    if version is None:
        return _status("psmux", "psmux", True, UNKNOWN, None, minimum, (None, ""))
    state = OUTDATED if version < MIN_PSMUX_VERSION else OK
    return _status(
        "psmux", "psmux", True, state, _format_version(version), minimum, fix_for(state)
    )


def _harness_fix(harness_key: str, winget_id: str | None) -> tuple[tuple[str, ...] | None, str]:
    from omnigent.onboarding import harness_install

    try:
        argv = tuple(harness_install.harness_install_command(harness_key))
    except (KeyError, ValueError):
        argv = ()
    needed = _which(argv[0]) if argv else None
    if argv and needed:
        return argv, harness_install.harness_install_display(harness_key)
    if winget_id is not None and winget_available():
        return _winget_fix(MISSING, winget_id, has_winget=True)
    runtime = argv[0] if argv else "installer"
    return None, f"install {runtime} first, then re-run"


def _check_harness_cli(
    key: str, name: str, harness: str, winget_id: str | None
) -> PrerequisiteStatus:
    from omnigent.onboarding import harness_install

    install_key = harness_install.ui_install_key(harness)
    if install_key is None:
        return _status(key, name, False, UNKNOWN, None, None, (None, ""))
    spec = harness_install.harness_install_spec(install_key)
    minimum = spec.min_version if spec is not None else None
    fix = _harness_fix(install_key, winget_id)
    if harness_install.harness_cli_binary(install_key) is None:
        return _status(key, name, False, MISSING, None, minimum, fix)
    version, _ = harness_install.harness_cli_version(install_key)
    if harness_install.harness_cli_installed(install_key):
        return _status(key, name, False, OK, version, minimum, fix)
    return _status(key, name, False, OUTDATED, version, minimum, fix)


def _check_copilot_cli() -> PrerequisiteStatus:
    # Copilot has no harness install spec; its CLI is installed from winget.
    fix = _winget_fix(MISSING, _COPILOT_ID, has_winget=winget_available())
    binary = _which("copilot")
    if binary is None:
        return _status("copilot", "GitHub Copilot CLI", False, MISSING, None, None, fix)
    try:
        output = subprocess.run(
            [binary, "--version"], capture_output=True, text=True, timeout=15, check=False
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        output = ""
    from omnigent.onboarding.harness_install import _parse_harness_cli_version

    version = _parse_harness_cli_version(output or "")
    return _status("copilot", "GitHub Copilot CLI", False, OK, version, None, fix)


def _check_claude() -> PrerequisiteStatus:
    return _check_harness_cli("claude", "Claude Code", "claude", _CLAUDE_ID)


def _check_codex() -> PrerequisiteStatus:
    return _check_harness_cli("codex", "Codex CLI", "codex", None)


CHECKS: dict[str, Callable[[], PrerequisiteStatus]] = {
    "psmux": _check_psmux,
    "winget": _check_winget,
    "claude": _check_claude,
    "codex": _check_codex,
    "copilot": _check_copilot_cli,
}


def check_prerequisite(key: str) -> PrerequisiteStatus:
    """Probe one prerequisite by key; a probe that raises reports ``unknown``."""
    try:
        return CHECKS[key]()
    except (OSError, ValueError, KeyError, ImportError, subprocess.SubprocessError):
        return PrerequisiteStatus(key, key, False, UNKNOWN, None, None, None, "")


def check_prerequisites(*, required_only: bool = False) -> list[PrerequisiteStatus]:
    """Probe every prerequisite (psmux first, then winget and the agent CLIs)."""
    statuses = [check_prerequisite(key) for key in CHECKS]
    return [item for item in statuses if item.required] if required_only else statuses


def psmux_servers_running() -> bool:
    """Whether any psmux process is alive (they belong to running sessions)."""
    import psutil

    for process in psutil.process_iter(["name"]):
        if (process.info.get("name") or "").lower() in _PSMUX_PROCESS_NAMES:
            return True
    return False


def _resolve_executable(argv: tuple[str, ...]) -> list[str]:
    # CreateProcess does not resolve .cmd shims such as npm; use the user's PATH.
    resolved = _which(argv[0])
    return [resolved or argv[0], *argv[1:]]


def fix_prerequisite(
    status: PrerequisiteStatus,
    *,
    runner: Callable[..., Any] = subprocess.run,
    psmux_running: Callable[[], bool] = psmux_servers_running,
) -> FixResult:
    """Run the fix for *status*, then re-check it.

    :returns: Success, a short message, the tail of the installer output and the new status.
    """

    def _result(success: bool, message: str, tail: str = "") -> FixResult:
        return FixResult(status.key, success, message, tail, check_prerequisite(status.key))

    if status.fix_argv is None:
        return FixResult(status.key, False, status.hint or "no automatic fix", "", status)
    if status.key == "psmux" and status.state == OUTDATED and psmux_running():
        return FixResult(status.key, False, CLOSE_SESSIONS_MESSAGE, "", status)
    try:
        completed = runner(
            _resolve_executable(status.fix_argv),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=FIX_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return _result(False, f"timed out after {FIX_TIMEOUT_S}s")
    except OSError as error:
        return _result(False, f"could not run {status.fix_argv[0]}: {error}")
    tail = f"{completed.stdout or ''}{completed.stderr or ''}"[-_OUTPUT_TAIL_CHARS:]
    after = check_prerequisite(status.key)
    if completed.returncode == 0 and after.state == OK:
        return FixResult(status.key, True, "ok", tail, after)
    if completed.returncode == 0:
        # A fresh install may not be on this process's PATH yet.
        return FixResult(
            status.key, False, "installed; open a new terminal and re-check", tail, after
        )
    return FixResult(status.key, False, f"exit code {completed.returncode}", tail, after)


def attention_line(statuses: list[PrerequisiteStatus]) -> str | None:
    """One line naming required prerequisites that need attention, else ``None``."""
    parts = []
    for item in statuses:
        if not (item.required and item.needs_attention):
            continue
        if item.state == MISSING:
            parts.append(f"{item.name} is not installed")
        else:
            parts.append(f"{item.name} {item.detected} < {item.minimum}")
    if not parts:
        return None
    return f"Prerequisites need attention: {'; '.join(parts)} - run `omni prerequisites --fix`"
