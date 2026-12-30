"""Fork-owned tests for the harness subprocess entry point."""

from __future__ import annotations

import os
import signal

import pytest
from fastapi import FastAPI

from omnigent.runtime.harnesses import _runner


def test_main_freezes_gc_and_arms_first_turn_freeze_before_serving(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The harness freezes its import graph and arms the first-turn freeze before serving."""
    from omnigent.runtime.harnesses import _scaffold

    calls: list[str] = []
    monkeypatch.setattr(_runner, "_configure_logging", lambda *_a: None)
    monkeypatch.setattr(_runner, "_load_harness_app", lambda *_a: FastAPI())
    monkeypatch.setattr(_runner.gc, "freeze", lambda: calls.append("freeze"))
    monkeypatch.setattr(_scaffold, "_freeze_gc_after_first_turn", False)

    class _Server(_runner._HardExitServer):
        def run(self) -> None:
            calls.append(f"serve armed={_scaffold._freeze_gc_after_first_turn}")

    monkeypatch.setattr(_runner, "_HardExitServer", _Server)
    ctrl_break = getattr(signal, "SIGBREAK", None)
    previous_handler = signal.getsignal(ctrl_break) if ctrl_break is not None else None
    try:
        _runner.main(
            [
                "--harness",
                "test",
                "--module",
                "tests.runtime.harnesses._test_harness",
                "--socket",
                "/tmp/example.sock",
                "--conversation-id",
                "conv_abc",
            ]
        )
    finally:
        if ctrl_break is not None:
            signal.signal(ctrl_break, previous_handler)

    assert calls == ["freeze", "serve armed=True"]


def test_the_programs_a_worker_starts_do_not_get_its_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every program a worker starts copies its environment, and the token opens its port."""
    monkeypatch.setenv("OMNIGENT_HARNESS_AUTH_TOKEN", "example-token")
    module = "tests.runtime.harnesses._test_harness"
    app = _runner._load_harness_app("test", module, "conv_abc")
    assert app.state.harness_auth_token == "example-token"
    assert "OMNIGENT_HARNESS_AUTH_TOKEN" not in os.environ
