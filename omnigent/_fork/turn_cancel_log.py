"""Log level for a cancelled runner turn (all platforms).

A user interrupt or a refused approval cancels the turn task on purpose; the
runner has already logged the request, so the cancellation is routine.
"""

from __future__ import annotations

import logging


def turn_cancel_log_level(*, interrupt_marked: bool, desync_marked: bool) -> int:
    """Return INFO for a user-requested cancellation, ERROR for an unexpected one.

    :param interrupt_marked: The session is in the runner's interrupted set.
    :param desync_marked: Desync recovery cancelled the turn (an error path).
    """
    if interrupt_marked and not desync_marked:
        return logging.INFO
    return logging.ERROR
