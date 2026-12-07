"""Absolute-path check for a workspace on a remote host."""

from __future__ import annotations

from omnigent.server.routes._workspace_validation import (
    _is_unc_path,
    _is_windows_absolute_path,
)


def is_host_absolute_path(path: str) -> bool:
    """Return whether *path* is absolute on a POSIX or a Windows host.

    :param path: A workspace path, e.g. ``"/srv/app"``, ``"D:\\work"``,
        ``"D:/work"`` or ``"\\\\server\\share\\app"``.
    :returns: ``True`` for POSIX, drive-letter and UNC absolute paths.
    """
    return path.startswith("/") or _is_windows_absolute_path(path) or _is_unc_path(path)
