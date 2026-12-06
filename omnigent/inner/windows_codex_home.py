"""Stage a Codex SDK session's private ``CODEX_HOME`` with a private Windows ACL.

The home receives copies of the user's Codex credentials, so upstream requires it to be
private to the user (POSIX mode ``0o700``). Windows mode bits cannot show that, so the
home lives under the Omnigent-created private root, whose ancestors are checked while
it is held open, and gets a protected DACL that grants only the user and SYSTEM (files
written into it inherit the same ACL). A home that cannot be made private is refused.
"""

from __future__ import annotations

import ctypes
import tempfile
from ctypes import wintypes as w
from pathlib import Path

from omnigent.inner import windows_attachments as acl

_HOMES_FOLDER = "codex-homes"
_READ_CONTROL_WRITE_DAC = 0x00020000 | 0x00040000
_SHARE_ALL = 0x7
_OPEN_EXISTING = 3
_BACKUP_SEMANTICS_NO_REPARSE = 0x02000000 | 0x00200000
_DACL_PROTECTED = 0x80000004


def homes_root() -> Path:
    """The per-user root that Windows Codex SDK homes are created under."""
    return acl.default_cache_root() / _HOMES_FOLDER


def _protect(kernel: object, security: object, home: Path, user: str) -> None:
    descriptor = w.LPVOID()
    sddl = f"D:P(A;OICI;FA;;;{user})(A;OICI;FA;;;SY)"
    acl._check(
        security.ConvertStringSecurityDescriptorToSecurityDescriptorW(  # type: ignore[attr-defined]
            sddl, 1, ctypes.byref(descriptor), None
        ),
        "Codex home DACL",
    )
    handle = kernel.CreateFileW(  # type: ignore[attr-defined]
        acl._native_path(home),
        _READ_CONTROL_WRITE_DAC,
        _SHARE_ALL,
        None,
        _OPEN_EXISTING,
        _BACKUP_SEMANTICS_NO_REPARSE,
        None,
    )
    try:
        acl._check(handle != acl._INVALID_HANDLE, "open Codex home")
        present, defaulted, dacl = w.BOOL(), w.BOOL(), w.LPVOID()
        acl._check(
            security.GetSecurityDescriptorDacl(  # type: ignore[attr-defined]
                descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)
            ),
            "Codex home DACL",
        )
        error = security.SetSecurityInfo(handle, 1, _DACL_PROTECTED, None, None, dacl, None)  # type: ignore[attr-defined]
        if error:
            raise OSError(error, "Codex home private ACL update failed")
        acl._validate_security(kernel, security, handle, user, cache=True)
    finally:
        if handle != acl._INVALID_HANDLE:
            kernel.CloseHandle(handle)  # type: ignore[attr-defined]
        kernel.LocalFree(descriptor)  # type: ignore[attr-defined]


def stage_private_home(prefix: str) -> Path:
    """
    Create a new private ``CODEX_HOME`` for one session.

    :param prefix: Folder name prefix, e.g. ``"omnigent-codex-home-"``.
    :returns: The new home, private to the current user and SYSTEM.
    :raises OSError: When the root or the home cannot be made private.
    """
    root = homes_root()
    root.mkdir(parents=True, exist_ok=True)
    with acl._locked_directory(root) as (kernel, security, user, _directory, _handle):
        home = Path(tempfile.mkdtemp(prefix=prefix, dir=root))
        try:
            _protect(kernel, security, home, user)
        except BaseException:
            home.rmdir()
            raise
    return home
