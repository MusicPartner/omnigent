"""Logical response-size limit for the local-tool stdout protocol."""

from __future__ import annotations

import functools
from typing import Any


def wrap_read_stdout_response(original: Any, module: Any) -> Any:
    """Reject an oversized response line before the original parses it."""

    @functools.wraps(original)
    def _read_stdout_response(stdout: bytes, returncode: int, stderr: bytes) -> str:
        if stdout:
            for line in stdout.decode(errors="replace").splitlines():
                if line.startswith(module._STDOUT_RESPONSE_PREFIX):
                    payload = line[len(module._STDOUT_RESPONSE_PREFIX) :]
                    if len(payload.encode("utf-8")) > module._MAX_RESPONSE_BYTES:
                        return "Error: tool response exceeds the 1 MiB limit"
                    break
        result: str = original(stdout, returncode, stderr)
        return result

    return _read_stdout_response
