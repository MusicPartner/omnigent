"""Owner-only ACLs for private Windows files and directories that already exist.

POSIX mode bits (``0o700``/``0o600``) say nothing on Windows, where a new path
inherits whatever its parent grants; under a shared TEMP that can include other
users. ``protect_private_path`` replaces the DACL with a protected one that
grants only the current user and reads it back through the verifier of
``claude_sdk_key_file``, so a path that cannot be made private is refused.
``keep_directory_private`` does so for the folders in which native sessions keep their logins.
"""

from __future__ import annotations

import ctypes
import os
import secrets
import stat
from ctypes import wintypes
from pathlib import Path

from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl
from omnigent.windows_reparse import is_link_or_reparse

_ERROR_ACCESS_DENIED = 5
_FILE_OBJECT = 1
_OWNER_SECURITY_INFORMATION = 0x1
_DACL_SECURITY_INFORMATION = 0x4
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
_SECURITY_DESCRIPTOR_REVISION = 1
_WIN_BUILTIN_ADMINISTRATORS_SID = 26


def protect_private_path(
    path: Path, *, directory: bool, finished: bool = True, pass_on: bool = True
) -> None:
    """Give ``path`` a protected, owner-only DACL and verify it (no-op off Windows).

    A directory's ACE is inheritable, so files created in it afterwards (and
    existing children) become owner-only too.

    :param path: Existing file or directory to protect.
    :param directory: Whether ``path`` is a directory.
    :param finished: ``False`` closes a directory with the same rights in two entries, which
        the verifier refuses, so that work left in it is not forgotten.
    :param pass_on: ``False`` leaves the existing content of a directory as it is; Windows
        needs more than a second for each thousand entries.
    :raises OSError: When the ACL cannot be applied or does not verify.
    """
    if os.name != "nt":
        return
    owner = _WindowsOwnerAcl()
    inherit = "OICI" if directory else ""
    entries = [inherit] if finished else ["", "OICIIO"]
    rights_text = "".join(f"(A;{flags};FA;;;{owner.sid_text})" for flags in entries)
    sddl = f"O:{owner.sid_text}D:P{rights_text}"
    pointer = ctypes.c_void_p
    descriptor = pointer()
    owner._check(
        owner.security.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, _SECURITY_DESCRIPTOR_REVISION, ctypes.byref(descriptor), None
        )
    )
    try:
        present, defaulted, dacl = wintypes.BOOL(), wintypes.BOOL(), pointer()
        owner._check(
            owner.security.GetSecurityDescriptorDacl(
                descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)
            )
        )
        # An elevated process creates files owned by Administrators; take ownership so the
        # owner check below passes for the current user.
        owner_sid, owner_defaulted = pointer(), wintypes.BOOL()
        owner._check(
            owner.security.GetSecurityDescriptorOwner(
                descriptor, ctypes.byref(owner_sid), ctypes.byref(owner_defaulted)
            )
        )
        owner.security.SetNamedSecurityInfoW.argtypes = [
            wintypes.LPWSTR,
            ctypes.c_int,
            wintypes.DWORD,
            pointer,
            pointer,
            pointer,
            pointer,
        ]
        owner.security.SetNamedSecurityInfoW.restype = wintypes.DWORD
        rights = _DACL_SECURITY_INFORMATION | _PROTECTED_DACL_SECURITY_INFORMATION

        def restrict(information: int) -> int:
            if not pass_on:
                done = owner.security.SetFileSecurityW(str(path), information, descriptor)
                return 0 if done else vars(ctypes)["get_last_error"]()
            return owner.security.SetNamedSecurityInfoW(
                str(path), _FILE_OBJECT, information, owner_sid, None, dacl, None
            )

        result = restrict(_OWNER_SECURITY_INFORMATION | rights)
        if result == _ERROR_ACCESS_DENIED:
            # A drive for data grants users Modify, which cannot set the owner, not even to the
            # present one; the owner may still set the rights. verify() reads both back.
            result = restrict(rights)
        if result:
            raise OSError(result, f"Could not restrict {path.name} to the current user")
    finally:
        owner.kernel.LocalFree(descriptor)
    if finished:
        owner.verify(path, directory=directory)


def open_directory(path: Path) -> Path:
    """Return *path* once it is a real, owner-only directory (not a link or junction).

    :raises OSError: When *path* is a reparse point, not a directory, or its ACL
        is not owner-only.
    """
    if getattr(os.lstat(path), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OSError(f"Directory {path.name} is a link or reparse point")
    if not path.is_dir():
        raise OSError(f"{path.name} is not a directory")
    _WindowsOwnerAcl().verify(path, directory=True)
    return path


def owned_by_this_user(path: Path) -> bool:
    """Return whether this user owns *path*; an elevated process creates as Administrators."""
    acl = _WindowsOwnerAcl()
    owner, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
    if acl.security.GetNamedSecurityInfoW(
        str(path),
        _FILE_OBJECT,
        _OWNER_SECURITY_INFORMATION,
        ctypes.byref(owner),
        None,
        None,
        None,
        ctypes.byref(descriptor),
    ):
        return False
    try:
        acl.security.IsWellKnownSid.argtypes = [ctypes.c_void_p, ctypes.c_int]
        return bool(
            acl.security.EqualSid(owner, acl.sid)
            or acl.security.IsWellKnownSid(owner, _WIN_BUILTIN_ADMINISTRATORS_SID)
        )
    finally:
        acl.kernel.LocalFree(descriptor)


def protect_private_path_if_present(path: Path) -> None:
    """Protect ``path`` when it exists; a missing path is left alone."""
    if path.exists():
        protect_private_path(path, directory=path.is_dir())


def _protect_content(folder: Path) -> None:
    """Make everything below the closed *folder* owner-only, each folder before its content.

    A link, a junction and a file with a second name are left: their rights count elsewhere too.
    """
    for entry in folder.iterdir():
        try:
            directory = entry.is_dir()
            if is_link_or_reparse(entry) or (not directory and entry.lstat().st_nlink > 1):
                continue
            protect_private_path(entry, directory=directory)
            # Until it was closed, another account could turn an open folder into a junction.
            if directory and not is_link_or_reparse(entry):
                _protect_content(entry)
        except OSError:
            # A running session removes files too.
            if os.path.lexists(entry):
                raise


def keep_directory_private(path: Path, *, content: bool, setting: str = "TEMP") -> None:
    """Make the existing directory *path* owner-only, whoever made it.

    An own folder keeps its content: running sessions live in it. A folder of another
    account, or of this user's account before a move to another domain, is moved aside
    and replaced by an empty one.

    :param path: Existing directory, e.g. ``omnigent-<id>`` in the temp folder.
    :param content: Whether what is in an own folder becomes owner-only too, as another account
        may have put it there. Not for a folder that holds all sessions: that takes minutes.
    :param setting: The variable that chooses the drive, for the message to the person.
    :raises OSError: When *path* is a link or junction, or cannot be made private.
    :raises RuntimeError: When nothing on its drive can be made private.
    """
    if is_link_or_reparse(path):
        raise OSError(f"{path} is a link or junction")
    acl = _WindowsOwnerAcl()
    try:
        acl.verify(path, directory=True)
        return
    except OSError:
        if owned_by_this_user(path):
            if content:
                # Closed, but not verified: when the content fails, the next start tries again.
                protect_private_path(path, directory=True, finished=False)
                _protect_content(path)
            protect_private_path(path, directory=True, pass_on=content)
            return
    # Proven private before the other folder moves: a volume without ACLs fails here.
    fresh = path.with_name(f"{path.name}.new-{secrets.token_hex(4)}")
    acl.create_directory(fresh)
    try:
        acl.verify(fresh, directory=True)
    except OSError as exc:
        fresh.rmdir()
        raise RuntimeError(
            f"The session was not started: {path} is on a drive that keeps no access rights "
            f"({exc}), so other accounts could read your sessions. Set {setting} to a folder on "
            "an NTFS drive."
        ) from exc
    try:
        path.rename(path.with_name(f"{path.name}.old-{secrets.token_hex(4)}"))
        fresh.rename(path)
    except OSError:
        fresh.rmdir()
        raise
