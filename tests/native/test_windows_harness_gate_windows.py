"""The Windows harness gate resolves the platform at call time and can fail a start."""

from __future__ import annotations

import pytest

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.native import windows_harness_gate as gate


def test_default_platform_is_read_at_call_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate, "IS_WINDOWS", False)
    assert gate.native_harness_unavailable_reason("cursor-native") is None
    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    assert gate.native_harness_unavailable_reason("cursor-native")


def test_ensure_raises_a_configuration_error_with_the_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    with pytest.raises(OmnigentError) as caught:
        gate.ensure_native_harness_available("cursor-native")
    assert caught.value.code == ErrorCode.HARNESS_NOT_CONFIGURED
    assert "cursor" in caught.value.message


def test_ensure_is_a_no_op_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate, "IS_WINDOWS", False)
    gate.ensure_native_harness_available("cursor-native")
