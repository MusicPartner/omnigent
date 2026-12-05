"""Report "a parent is a file" for ``host.create_dir`` on Windows as on POSIX (fork feature).

Under a regular file, ``os.makedirs`` raises ``NotADirectoryError`` on POSIX but
``FileNotFoundError`` (WinError 3, "path not found") on Windows, so the folder picker
showed a generic ``mkdir failed`` error instead of the expected explanation.
"""

from __future__ import annotations

import functools
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

PARENT_NOT_A_DIRECTORY = "a parent path component is not a directory"


def _parent_is_a_file(path: str) -> bool:
    return any(parent.is_file() for parent in Path(os.path.expanduser(path)).parents)


def wrap_handle_create_dir(original: Callable[..., Any]) -> Callable[..., Any]:
    """Map a failed create under a file to the POSIX ``NotADirectoryError`` answer."""

    @functools.wraps(original)
    def _handle_create_dir(self: Any, frame: Any) -> Any:
        result = original(self, frame)
        if result.status == "failed" and _parent_is_a_file(frame.path):
            return type(result)(
                request_id=frame.request_id, status="ok", error=PARENT_NOT_A_DIRECTORY
            )
        return result

    return _handle_create_dir
