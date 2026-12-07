"""A deleted session's missing agent is logged as one line, not a traceback (fork patch)."""

from __future__ import annotations

import logging

import pytest

from omnigent.runner import app as runner_app


def _records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "omnigent.runner.app"]


def test_missing_agent_logs_one_line_without_traceback(caplog: pytest.LogCaptureFixture) -> None:
    exc = runner_app.SessionAgentMissingError("No agent spec found for agent_id='agent_x'")
    with caplog.at_level(logging.DEBUG):
        detail = runner_app._spec_resolve_error_detail(exc)

    records = _records(caplog)
    assert len(records) == 1
    assert records[0].levelno == logging.INFO
    assert records[0].exc_info is None
    assert detail.startswith("Could not load the agent spec (SessionAgentMissingError).")
    assert "agent_x" not in detail


def test_unexpected_resolver_error_keeps_its_traceback(caplog: pytest.LogCaptureFixture) -> None:
    exc = RuntimeError("spec_resolver: GET /v1/agents/x failed with HTTP 500")
    with caplog.at_level(logging.DEBUG):
        detail = runner_app._spec_resolve_error_detail(exc)

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert warnings[0].exc_info is not None
    assert "HTTP 500" in detail
