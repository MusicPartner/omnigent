"""Fork-owned process logging tests, kept out of the upstream test module."""

from __future__ import annotations

import logging
import sys
import weakref
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from omnigent import process_logging
from omnigent._fork.process_logging_quiet_http import _quiet_http_clients
from omnigent.process_logging import PROCESS_LOG_FILE_ENV_VAR, configure_process_logging

_HTTP_CLIENT_NAMES = ("httpx", "httpcore")


@pytest.fixture(autouse=True)
def _isolated_terminal_writers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep one test's terminal writers and mirror mode out of the next test."""
    monkeypatch.setattr(process_logging, "_shared_terminal_writers", {})
    monkeypatch.setattr(process_logging, "_live_terminal_writers", weakref.WeakSet())
    monkeypatch.setattr(process_logging, "_threaded_terminal_mirrors", 0)


@pytest.fixture
def _http_client_levels_reset() -> Iterator[None]:
    """Start with httpx/httpcore levels unset and put back whatever the test left."""
    loggers = [logging.getLogger(name) for name in _HTTP_CLIENT_NAMES]
    saved = [logger.level for logger in loggers]
    for logger in loggers:
        logger.setLevel(logging.NOTSET)
    yield
    for logger, level in zip(loggers, saved, strict=True):
        logger.setLevel(level)


def test_configure_process_logging_quiets_http_clients_on_windows_only(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    _http_client_levels_reset: None,
) -> None:
    """On Windows httpx stays at WARNING; elsewhere upstream's INFO request lines stay on."""
    monkeypatch.delenv(PROCESS_LOG_FILE_ENV_VAR, raising=False)
    logger_name = "omnigent.test_process_logging_http"
    try:
        configure_process_logging(
            "runner",
            log_path=tmp_path / "runner.log",
            logger_names=(logger_name,),
            root=False,
        )
        expected = logging.WARNING if sys.platform == "win32" else logging.NOTSET
        for name in _HTTP_CLIENT_NAMES:
            assert logging.getLogger(name).level == expected
    finally:
        logger = logging.getLogger(logger_name)
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()


def test_quiet_http_clients_passes_upstream_through_off_windows(
    monkeypatch: pytest.MonkeyPatch,
    _http_client_levels_reset: None,
) -> None:
    """Off Windows the wrapper calls upstream unchanged and leaves httpx at its level."""
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def upstream(*args: Any, **kwargs: Any) -> str:
        calls.append((args, kwargs))
        return "upstream"

    monkeypatch.setattr(sys, "platform", "linux")
    wrapped: Callable[..., Any] = _quiet_http_clients(upstream, None)
    assert wrapped("runner", log_path=None) == "upstream"
    assert calls == [(("runner",), {"log_path": None})]
    for name in _HTTP_CLIENT_NAMES:
        assert logging.getLogger(name).level == logging.NOTSET


def test_quiet_http_clients_sets_warning_on_windows(
    monkeypatch: pytest.MonkeyPatch,
    _http_client_levels_reset: None,
) -> None:
    """On Windows the wrapper runs upstream, then keeps httpx and httpcore at WARNING."""

    def upstream(*args: Any, **kwargs: Any) -> str:
        return "upstream"

    monkeypatch.setattr(sys, "platform", "win32")
    wrapped: Callable[..., Any] = _quiet_http_clients(upstream, None)
    assert wrapped() == "upstream"
    for name in _HTTP_CLIENT_NAMES:
        assert logging.getLogger(name).level == logging.WARNING
