"""A user-requested turn cancellation is logged at INFO, an unexpected one at ERROR."""

from __future__ import annotations

import logging

import pytest

from omnigent._fork.turn_cancel_log import turn_cancel_log_level


@pytest.mark.parametrize(
    ("interrupt_marked", "desync_marked", "session_deleted", "expected"),
    [
        (True, False, False, logging.INFO),
        (False, False, False, logging.ERROR),
        (True, True, False, logging.ERROR),
        (False, True, False, logging.ERROR),
        (False, False, True, logging.INFO),
        (False, True, True, logging.ERROR),
    ],
)
def test_turn_cancel_log_level(
    interrupt_marked: bool, desync_marked: bool, session_deleted: bool, expected: int
) -> None:
    assert (
        turn_cancel_log_level(
            interrupt_marked=interrupt_marked,
            desync_marked=desync_marked,
            session_deleted=session_deleted,
        )
        == expected
    )
