"""Windows-safe listener socket options for loopback servers."""

from __future__ import annotations

import os
import socket


def set_listener_reuse_option(sock: socket.socket) -> None:
    """Apply the bind-reuse policy before ``bind``.

    POSIX keeps ``SO_REUSEADDR`` (fast restarts). On Windows that flag lets two
    processes share one port, so ``SO_EXCLUSIVEADDRUSE`` is used instead.
    """
    if os.name == "nt":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
