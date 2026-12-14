"""Windows writer for the routing endpoint advertisement.

The advertisement carries a bearer token. Upstream restricts it with ``os.fchmod``,
which Windows does not have, so every Smart Routing launch lost its router there.
On Windows the file is written with an owner-only DACL instead.
"""

from __future__ import annotations

import functools
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent._platform import IS_WINDOWS


def wrap_write_advertisement(module: Any, original: Callable[..., Path]) -> Callable[..., Path]:  # type: ignore[explicit-any]
    """Write the advertisement owner-only on Windows; other platforms keep upstream's writer."""

    @functools.wraps(original)
    def write_advertisement(
        bridge_dir: Path,
        *,
        url: str,
        token: str,
        session_id: str | None = None,
        filename: str = module.ADVERTISEMENT_FILE,
    ) -> Path:
        if not IS_WINDOWS:
            return original(
                bridge_dir, url=url, token=token, session_id=session_id, filename=filename
            )
        from omnigent.windows_auth_tokens import write_private_bytes_file

        bridge_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = bridge_dir / filename
        payload: dict[str, object] = {
            "url": url,
            "token": token,
            "pid": os.getpid(),
            "updated_at": time.time(),
        }
        if session_id is not None:
            payload["session_id"] = session_id
        # Atomic replace from a unique temp file, so concurrent re-advertisements
        # never expose a partial file; fails closed when the DACL cannot be set.
        write_private_bytes_file(
            path, json.dumps(payload).encode("utf-8"), what="the routing endpoint token"
        )
        return path

    return write_advertisement
