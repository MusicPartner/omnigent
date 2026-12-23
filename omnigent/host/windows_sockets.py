"""Windows-safe listener socket options and the sockets Windows does not have."""

from __future__ import annotations

import functools
import os
import socket
from collections.abc import Callable
from types import ModuleType
from typing import Any


def wrap_bind_workspace_socket(
    module: ModuleType, original: Callable[[], Any]
) -> Callable[[], Any]:
    """Say once, without a traceback, that a host without Unix sockets has no direct access.

    :param module: ``omnigent.host.workspace_binding``; its logger is used.
    :param original: Upstream's ``bind_workspace_socket``.
    """

    @functools.wraps(original)
    def bind_workspace_socket() -> Any:
        if not hasattr(socket, "AF_UNIX"):
            module._logger.info("This host has no Unix sockets; direct workspace access is off")
            return None
        return original()

    return bind_workspace_socket


def set_listener_reuse_option(sock: socket.socket) -> None:
    """Apply the bind-reuse policy before ``bind``.

    POSIX keeps ``SO_REUSEADDR`` (fast restarts). On Windows that flag lets two
    processes share one port, so ``SO_EXCLUSIVEADDRUSE`` is used instead.
    """
    if os.name == "nt":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
