"""Owner-only Windows storage for the routing endpoint advertisement.

Upstream writes the advertisement, which carries the loopback endpoint's bearer token,
through ``os.fchmod(..., 0o600)``. Windows has no ``fchmod`` and ``chmod`` changes no ACL,
so the write raised and a Smart Routing native session could not start. On Windows the
file gets a protected owner-only DACL instead and fails closed when that cannot be applied.
"""

from __future__ import annotations

import functools
import json
import os
import time
from collections.abc import Callable
from pathlib import Path

from omnigent._platform import IS_WINDOWS
from omnigent.windows_auth_tokens import write_private_bytes_file

WriteAdvertisement = Callable[..., Path]


def wrap_write_advertisement(
    original: WriteAdvertisement, default_filename: str
) -> WriteAdvertisement:
    """Write the advertisement with an owner-only DACL on Windows; POSIX keeps upstream."""

    @functools.wraps(original)
    def write_advertisement(
        bridge_dir: Path,
        *,
        url: str,
        token: str,
        session_id: str | None = None,
        filename: str = default_filename,
    ) -> Path:
        if not IS_WINDOWS:
            return original(
                bridge_dir, url=url, token=token, session_id=session_id, filename=filename
            )
        payload: dict[str, object] = {
            "url": url,
            "token": token,
            "pid": os.getpid(),
            "updated_at": time.time(),
        }
        if session_id is not None:
            payload["session_id"] = session_id
        path = Path(bridge_dir) / filename
        write_private_bytes_file(
            path, json.dumps(payload).encode("utf-8"), what="the routing advertisement"
        )
        return path

    return write_advertisement
