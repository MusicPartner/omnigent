"""Fork behaviour layered on process logging."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from omnigent.process_logging import PROCESS_LOG_FILE_ENV_VAR, configure_process_logging


def test_configure_process_logging_keeps_http_client_requests_out_of_the_log(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """httpx logs every request at INFO; the process log keeps only warnings from it."""
    monkeypatch.delenv(PROCESS_LOG_FILE_ENV_VAR, raising=False)
    logger_name = "omnigent.test_process_logging_http"
    try:
        configure_process_logging(
            "runner",
            log_path=tmp_path / "runner.log",
            logger_names=(logger_name,),
            root=False,
        )
        assert logging.getLogger("httpx").getEffectiveLevel() == logging.WARNING
        assert logging.getLogger("httpcore").getEffectiveLevel() == logging.WARNING
    finally:
        logger = logging.getLogger(logger_name)
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
