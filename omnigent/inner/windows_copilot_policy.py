"""Copilot write paths on Windows: backslashes are the separator they are.

The Copilot CLI names write targets with backslashes, which the upstream path
normalisation refuses.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from omnigent import _platform


def wrap_normalize_write_path(
    original: Callable[..., str], invalid: type[Exception]
) -> Callable[..., str]:
    """On Windows, read a backslash in a Copilot write path as the separator it is.

    A UNC or device path (``\\\\host\\share``, ``//?/...``) is refused with *invalid*
    before resolving it would contact the named host.
    """

    @functools.wraps(original)
    def _normalize_copilot_write_path(path: str, **kwargs: Any) -> str:  # type: ignore[explicit-any]
        if _platform.IS_WINDOWS:
            path = path.replace("\\", "/")
            if path.startswith("//"):
                raise invalid("Copilot write path is invalid.")
        return original(path, **kwargs)

    return _normalize_copilot_write_path
