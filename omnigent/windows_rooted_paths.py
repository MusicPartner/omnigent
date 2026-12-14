"""Which client paths name a full Windows location: a drive path or a UNC share path.

``os.path.isabs`` is True for ``\\x`` and the ``\\\\?\\`` device namespace, so a
browse route built on it takes them as absolute. Only a full drive path or a
UNC share path names one location whatever the current drive; everything else
is left to the relative validator, which refuses any drive, share or root.
These rules use ``ntpath`` on every platform.
"""

from __future__ import annotations

import ntpath

_SEPARATORS = "\\/"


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
