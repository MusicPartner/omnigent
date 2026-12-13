"""No-follow opens for the ``upload_file`` tool on Windows, where ``dir_fd`` is missing.

Upstream ``upload_file.safe_open`` reopens each component with ``dir_fd`` and
``O_NOFOLLOW`` and opens by path where those are missing, so on Windows a
directory swapped for a junction after ``safe_resolve`` checked it redirected the
upload outside the workspace. This leaf looks each component and the file up in
its parent directory's handle instead, refusing a component or file that is a
link, junction or other reparse point.
"""

from __future__ import annotations

import errno
import functools
import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

from omnigent.windows_reparse import (
    FILE_READ_ATTRIBUTES,
    GENERIC_READ,
    hold_directories,
    is_plain_name,
    open_beneath,
    reparse_tag,
)


def safe_open(resolved: Path, workspace: Path) -> BinaryIO:
    """Open a path ``safe_resolve`` accepted, keeping it confined at open time (Windows form).

    Same contract as upstream ``upload_file.safe_open``.

    :param resolved: Path returned by ``safe_resolve`` for *workspace*.
    :param workspace: The workspace root directory.
    :returns: The file opened for binary reading.
    :raises ValueError: If the path is outside the workspace or is not a regular file.
    :raises OSError: If a component is missing or is now a link or junction.
    """
    root = workspace.resolve()
    parts = resolved.relative_to(root).parts
    if not parts:
        raise ValueError(f"Not a regular file: {resolved.name}")
    for part in parts:
        if not is_plain_name(part):
            raise OSError(errno.EINVAL, "name Windows would rewrite or treat as a stream", part)
    with hold_directories(root, parts[:-1], follow_base=True) as parent:
        fd = open_beneath(parent, parts[-1], GENERIC_READ | FILE_READ_ATTRIBUTES)
    try:
        if reparse_tag(fd):
            raise OSError(errno.ELOOP, "file is a link or junction", parts[-1])
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"Not a regular file: {resolved.name}")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def wrap_safe_open(original: Callable[[Path, Path], BinaryIO]) -> Callable[[Path, Path], BinaryIO]:
    """Route ``upload_file.safe_open`` to :func:`safe_open` on Windows."""

    @functools.wraps(original)
    def wrapper(resolved: Path, workspace: Path) -> BinaryIO:
        from omnigent._platform import IS_WINDOWS

        if IS_WINDOWS:
            return safe_open(resolved, workspace)
        return original(resolved, workspace)

    return wrapper
