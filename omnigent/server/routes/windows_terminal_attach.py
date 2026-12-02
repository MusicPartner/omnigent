"""Terminal attach helpers for tunnel close codes and psmux capture attach."""

from __future__ import annotations

from starlette import status
from websockets.frames import EXTERNAL_CLOSE_CODES


def sendable_close_code(code: int | None) -> int:
    """Return a close code that can be sent to a browser, else an internal error.

    Tunnel aborts use internal codes such as 1006, which cannot be sent.

    :param code: Close code reported by the runner tunnel, e.g. ``1006``.
    """
    if code is not None and (code in EXTERNAL_CLOSE_CODES or 3000 <= code < 5000):
        return code
    return status.WS_1011_INTERNAL_ERROR
