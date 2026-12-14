"""Fork-owned process logging tests, kept out of the upstream test module."""

from __future__ import annotations

import logging
import weakref
from pathlib import Path

import pytest

from omnigent import process_logging
from omnigent.process_logging import PROCESS_LOG_FILE_ENV_VAR, configure_process_logging


@pytest.fixture(autouse=True)
def _isolated_terminal_writers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep one test's terminal writers and mirror mode out of the next test."""
    monkeypatch.setattr(process_logging, "_shared_terminal_writers", {})
    monkeypatch.setattr(process_logging, "_live_terminal_writers", weakref.WeakSet())
    monkeypatch.setattr(process_logging, "_threaded_terminal_mirrors", 0)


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


_CHILD_WRITES_BOTH_STREAMS = """
import os
print("stdout-before", flush=True)
with open(os.environ["OMNIGENT_PROCESS_LOG_FILE"], "a") as log:
    print("log-record", file=log)
print("stdout-after", flush=True)
"""


def test_child_stdout_never_overwrites_records_appended_to_its_process_log(
    tmp_path: Path,
) -> None:
    """A child's captured stdout and its own log handler share one file; both append."""
    import os
    import subprocess
    import sys

    path, handle = process_logging.open_process_log_file("probe", root=tmp_path)
    with handle:
        subprocess.run(
            [sys.executable, "-c", _CHILD_WRITES_BOTH_STREAMS],
            stdout=handle,
            stderr=handle,
            env={**os.environ, PROCESS_LOG_FILE_ENV_VAR: str(path)},
            check=True,
            timeout=30,
        )
        handle.write(b"parent-after\n")
    assert path.read_text().splitlines() == [
        "stdout-before",
        "log-record",
        "stdout-after",
        "parent-after",
    ]
