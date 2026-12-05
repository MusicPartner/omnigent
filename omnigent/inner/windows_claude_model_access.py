"""Let Claude model access read ``.credentials.json`` on Windows.

The OAuth reader opens the file with ``O_NOFOLLOW | O_NONBLOCK``, which Windows lacks,
so the ``AttributeError`` surfaced as "sign in again". Supplying ``0`` for the missing
flags keeps the reader's other guards: the resolved path is compared before and after
the read, and hard-linked or non-regular files are refused.
"""

from __future__ import annotations

from types import ModuleType
from typing import Any

from omnigent.native.windows_mux_shim import _ModuleProxy

_POSIX_ONLY_OPEN_FLAGS = ("O_NOFOLLOW", "O_NONBLOCK")


def proxy_os(real_os: ModuleType) -> Any:
    """Return an ``os`` stand-in that defines the POSIX-only open flags as ``0`` when absent."""
    overrides = {name: getattr(real_os, name, 0) for name in _POSIX_ONLY_OPEN_FLAGS}
    return _ModuleProxy(real_os, overrides)
