"""A user-requested turn cancellation is logged at INFO, an unexpected one at ERROR."""

from __future__ import annotations

import logging

import pytest

from omnigent._fork.turn_cancel_log import turn_cancel_log_level


@pytest.mark.parametrize(
    ("interrupt_marked", "desync_marked", "expected"),
    [
        (True, False, logging.INFO),
        (False, False, logging.ERROR),
        (True, True, logging.ERROR),
        (False, True, logging.ERROR),
    ],
)
def test_turn_cancel_log_level(interrupt_marked: bool, desync_marked: bool, expected: int) -> None:
    assert (
        turn_cancel_log_level(interrupt_marked=interrupt_marked, desync_marked=desync_marked)
        == expected
    )
