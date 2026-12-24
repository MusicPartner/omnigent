"""A Windows test directory that inherits no access rights."""

from __future__ import annotations

import contextlib
import ctypes
import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path

from omnigent.inner import windows_attachments


@contextlib.contextmanager
def private_directory() -> Iterator[Path]:
    """Yield a directory under the profile that only the user and SYSTEM may open.

    AppData, where ``tmp_path`` lives, can grant other accounts access. The grants are
    not inheritable: files made in the directory keep their own access list when the
    code under test replaces the directory's.
    """
    # Tests also write siblings of their directory ("-outside" files); the container
    # keeps those out of the profile and is removed with them.
    container = Path.home() / f"Omnigent-PrivateTests-{uuid.uuid4().hex}"
    path = container / "work"
    kernel, security = windows_attachments._windows()
    user = windows_attachments._current_user(kernel, security)
    with windows_attachments._private_attributes(
        kernel, security, user, directory=True
    ) as attributes:
        assert kernel.CreateDirectoryW(str(container), ctypes.byref(attributes))
        assert kernel.CreateDirectoryW(str(path), ctypes.byref(attributes))
    try:
        yield path
    finally:
        shutil.rmtree(container)
