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


def workspace_root(workspace: str | None) -> str:
    """The form of a recorded workspace that :func:`workspace_holds` compares.

    :param workspace: E.g. ``"/home/u/repo/"`` or ``"C:\\repo"``.
    :returns: ``"/home/u/repo"`` / ``"C:/repo"``, or ``""`` for no absolute path and for a whole
        disk (``"/"``, ``"C:\\"``), which would hold every path.
    """
    root = (workspace or "").rstrip("/")
    if _DRIVE.match(f"{root}/"):
        root = root.replace("\\", "/").rstrip("/")
        return root if len(root) > len("C:") else ""
    return root if root.startswith("/") else ""


def workspace_holds(root: str, absolute_path: str) -> bool:
    """Whether *absolute_path* is inside *root*, a non-empty :func:`workspace_root`.

    Windows ignores case, so a drive path does too. ``absolute_path[len(root) + 1:]`` is then the
    path inside the workspace.
    """
    start, prefix = absolute_path[: len(root) + 1], f"{root}/"
    return start == prefix or (not root.startswith("/") and start.lower() == prefix.lower())
