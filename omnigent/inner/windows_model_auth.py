"""Fail closed where POSIX ownership checks cannot verify a credential helper."""

from __future__ import annotations

import functools
import os
from collections.abc import Callable
from pathlib import Path

UNVERIFIABLE_PROVENANCE = (
    "trusted authentication executable provenance cannot be verified on this platform"
)


def wrap_validate_provenance_chain(
    original: Callable[[Path], None],
) -> Callable[[Path], None]:
    """Refuse a helper path when the platform has no POSIX user ids (Windows).

    The upstream check compares owners with ``os.getuid()``. Without it the check
    cannot prove that another user is unable to replace the helper, so it refuses
    with the same ``PermissionError`` an unsafe POSIX path raises.
    """

    @functools.wraps(original)
    def _validate_provenance_chain(path: Path) -> None:
        if not hasattr(os, "getuid"):
            raise PermissionError(UNVERIFIABLE_PROVENANCE)
        original(path)

    return _validate_provenance_chain
