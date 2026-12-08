"""Windows drive and UNC paths on the session filesystem routes.

The routes re-add a leading slash to a host-absolute path (``/etc``), which turns
``C:/x`` into ``/C:/x`` and ``//server/share/f`` into ``/server/share/f``. These
helpers keep both Windows forms intact, in forward-slash form.
"""

from __future__ import annotations

import re

_DRIVE = re.compile(r"^[A-Za-z]:[/\\]")
# `\\server\share` or `//server/share`: a server name, then a share name.
_UNC = re.compile(r"^(?:\\\\|//)[^/\\]+[/\\][^/\\]")


def normalize_windows_browse_path(client_path: str) -> str | None:
    """Return *client_path* in forward-slash form when it is a Windows drive or UNC path.

    :param client_path: Decoded request path, e.g. ``"C:/repo/a.py"`` or
        ``"\\\\server\\share\\a.txt"``.
    :returns: ``"C:/repo/a.py"`` / ``"//server/share/a.txt"``, or ``None`` for any other path.
    """
    if _DRIVE.match(client_path) or _UNC.match(client_path):
        return client_path.replace("\\", "/")
    return None


def runner_segment_prefix(path: str) -> str | None:
    """Return the runner URL prefix a normalized Windows path needs in place of ``%2F``.

    :param path: Browse path, e.g. ``"C:/repo/a.py"`` or ``"//server/share/a.txt"``.
    :returns: ``""`` for a drive path, ``"%2F%2F"`` for a UNC path, ``None`` for any other.
    """
    if _DRIVE.match(path):
        return ""
    if _UNC.match(path):
        return "%2F%2F"
    return None
