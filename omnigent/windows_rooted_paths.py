"""Which client paths carry a Windows drive, share, device prefix or root.

A workspace-relative path must have none of them. ``os.path.isabs`` is False
for a drive-relative ``C:name`` and for a bare ``C:``, so a validator built on
it accepts both, and joining one onto the workspace root names a path on that
drive's current directory instead. These rules use ``ntpath`` on every
platform, so they name the Windows forms whatever platform runs the check.
"""

from __future__ import annotations

import ntpath

_SEPARATORS = "\\/"


def has_drive_or_root(path: str) -> bool:
    """Whether *path* names a drive, UNC share, device namespace or root.

    True for ``C:``, ``C:name``, ``C:/x``, ``/x``, ``\\x``, ``\\\\server\\share``,
    ``\\\\?\\C:\\x`` and ``\\\\.\\pipe\\x``; False for ``a/b`` and ``a\\b``.
    """
    drive, root, _ = ntpath.splitroot(path)
    return bool(drive or root)


def _is_device_drive(drive: str) -> bool:
    # \\?\ and \\.\ name the device namespace, not a server share.
    return (
        len(drive) >= 3
        and drive[0] in _SEPARATORS
        and drive[1] in _SEPARATORS
        and drive[2] in "?."
        and (len(drive) == 3 or drive[3] in _SEPARATORS)
    )


def is_qualified_path(path: str) -> bool:
    """Whether *path* is a full drive path (``C:\\x``, ``C:/x``) or a UNC share path.

    A drive without a root (``C:x``), a root without a drive (``/x``), a server
    without a share and the ``\\\\?\\`` and ``\\\\.\\`` device namespaces are not.
    """
    drive, root, _ = ntpath.splitroot(path)
    if len(drive) == 2 and drive[1] == ":":
        return bool(root)
    if len(drive) < 2 or drive[0] not in _SEPARATORS or drive[1] not in _SEPARATORS:
        return False
    if _is_device_drive(drive):
        return False
    server_and_share = [part for part in drive[2:].replace("/", "\\").split("\\") if part]
    return len(server_and_share) == 2
