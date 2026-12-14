"""A Windows host ignores session env handoffs instead of failing the runner launch.

Windows has no ``os.O_NONBLOCK``; the daemon's handoff read must not depend on it,
or every launch frame that names a handoff ID fails before the runner starts.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from omnigent.host import session_env
from omnigent.host.session_env import _handoff_path, consume_session_env_handoff


@pytest.fixture(autouse=True)
def _windows_daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data_dir = tmp_path / "data"
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(data_dir))
    monkeypatch.setattr(session_env, "IS_WINDOWS", True)
    monkeypatch.delattr(os, "O_NONBLOCK", raising=False)
    return data_dir


def _plant(session_id: str, handoff_id: str, payload: dict[str, str]) -> Path:
    path = _handoff_path(session_id, handoff_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_launch_without_a_waiting_handoff_starts_with_no_forwarded_values() -> None:
    assert consume_session_env_handoff("conv_a", "launch-1") == {}


def test_planted_handoff_is_removed_and_never_forwarded(
    caplog: pytest.LogCaptureFixture,
) -> None:
    path = _plant("conv_a", "launch-1", {"ARCATERM_CAPABILITY": "planted-capability"})

    assert consume_session_env_handoff("conv_a", "launch-1") == {}

    assert not path.exists()
    assert "cannot be verified on Windows" in caplog.text
    assert "planted-capability" not in caplog.text


def test_traversal_shaped_handoff_id_reads_nothing_outside_the_handoff_dir(
    _windows_daemon: Path,
) -> None:
    outside = _windows_daemon / "outside.json"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_text(json.dumps({"ARCATERM_CAPABILITY": "outside"}), encoding="utf-8")

    assert consume_session_env_handoff("conv_a", "..\\..\\outside") == {}
    assert consume_session_env_handoff("conv_a", str(outside)) == {}

    assert outside.exists()
