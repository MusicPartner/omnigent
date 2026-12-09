"""Log level for a cancelled runner turn (all platforms).

A user interrupt, a refused approval or a session delete cancels the turn task
on purpose; the runner has already logged the request, so the cancellation is
routine.
"""

from __future__ import annotations

import logging


def turn_cancel_log_level(
    *, interrupt_marked: bool, desync_marked: bool, session_deleted: bool = False
) -> int:
    """Return INFO for an expected cancellation, ERROR for an unexpected one.

    :param interrupt_marked: The session is in the runner's interrupted set.
    :param desync_marked: Desync recovery cancelled the turn (an error path).
    :param session_deleted: The session is being deleted, which cancels its turn.
    """
    if desync_marked:
        return logging.ERROR
    if interrupt_marked or session_deleted:
        return logging.INFO
    return logging.ERROR
