"""Native Windows interactive shells for the web UI's "New shell" terminals."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path

from omnigent import _platform

#: Offered in default order: PowerShell 7, Windows PowerShell, cmd, then Git Bash.
NATIVE_WINDOWS_SHELLS = ("pwsh", "powershell", "cmd")
_GIT_BASH = "bash"
_WINDOWS_SHELL_NAMES = frozenset({*NATIVE_WINDOWS_SHELLS, _GIT_BASH})


def _is_wsl_launcher(path: str) -> bool:
    """Whether *path* is the WSL ``bash.exe`` stub (System32 or the WindowsApps alias)."""
    lowered = path.replace("/", "\\").lower()
    return "\\windows\\system32\\" in lowered or "\\windowsapps\\" in lowered


def _find_git_bash() -> str | None:
    """Return Git for Windows' ``bash.exe``, never the WSL launcher."""
    candidates: list[str] = []
    git = shutil.which("git")
    if git:
        root = Path(git).resolve().parent.parent
        candidates += [str(root / "bin" / "bash.exe"), str(root / "usr" / "bin" / "bash.exe")]
    on_path = shutil.which("bash")
    if on_path:
        candidates.append(on_path)
    for candidate in candidates:
        if os.path.isfile(candidate) and not _is_wsl_launcher(candidate):
            return candidate
    return None


def resolve_windows_shell(name: str) -> str | None:
    """Resolve a Windows shell basename to an executable, or ``None`` when absent."""
    if name == _GIT_BASH:
        return _find_git_bash()
    if name in NATIVE_WINDOWS_SHELLS:
        return shutil.which(name)
    return None


def installed_windows_shells() -> list[str]:
    """Ordered shell names that exist here; ``cmd`` always closes the list."""
    found = [name for name in (*NATIVE_WINDOWS_SHELLS, _GIT_BASH) if resolve_windows_shell(name)]
    return found or ["cmd"]


def wrap_normalize_interactive_shells(
    original: Callable[[object], list[str]],
) -> Callable[[object], list[str]]:
    """Accept the Windows shell names alongside the upstream POSIX ones."""

    def normalize_interactive_shells(shells: object) -> list[str]:
        if not _platform.IS_WINDOWS:
            return original(shells)
        if not isinstance(shells, (list, tuple)):
            return []
        normalized: list[str] = []
        for shell in shells:
            if (
                isinstance(shell, str)
                and shell in _WINDOWS_SHELL_NAMES
                and shell not in normalized
            ):
                normalized.append(shell)
        return normalized

    return normalize_interactive_shells


def normalize_host_reported_shells(shells: object) -> list[str]:
    """Normalize a connected host's shell inventory on the server, whatever the server runs on.

    The inventory describes the host, so a Windows server keeps a Linux host's ``zsh`` and a
    Linux server keeps a Windows host's ``pwsh``. Unknown names still drop out.

    :param shells: The host-reported names, e.g. ``["zsh", "bash"]`` or ``["pwsh", "cmd"]``.
    :returns: Known shell basenames in input order, without duplicates.
    """
    if not isinstance(shells, (list, tuple)):
        return []
    known = _platform._KNOWN_INTERACTIVE_SHELLS | _WINDOWS_SHELL_NAMES
    normalized: list[str] = []
    for shell in shells:
        if isinstance(shell, str) and shell in known and shell not in normalized:
            normalized.append(shell)
    return normalized


def wrap_resolve_interactive_shell(
    original: Callable[[str], str | None],
) -> Callable[[str], str | None]:
    """Resolve Windows shell names; POSIX-only names stay unresolved on Windows."""

    def resolve_interactive_shell(name: str) -> str | None:
        if not _platform.IS_WINDOWS:
            return original(name)
        return resolve_windows_shell(name)

    return resolve_interactive_shell


def wrap_default_interactive_shell(original: Callable[[], str]) -> Callable[[], str]:
    """Default to the first installed native shell instead of ``bash``."""

    def default_interactive_shell() -> str:
        if not _platform.IS_WINDOWS:
            return original()
        return installed_windows_shells()[0]

    return default_interactive_shell


def wrap_installed_interactive_shells(
    original: Callable[[], list[str]],
) -> Callable[[], list[str]]:
    """Offer the installed native Windows shells, default first."""

    def installed_interactive_shells() -> list[str]:
        if not _platform.IS_WINDOWS:
            return original()
        return installed_windows_shells()

    return installed_interactive_shells
