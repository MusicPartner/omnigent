"""Windows guard for the Databricks Copilot gateway."""

from __future__ import annotations

import pytest

from omnigent.inner import copilot_gateway_windows as guard


def test_windows_refuses_a_session_that_requests_the_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(guard, "IS_WINDOWS", True)
    monkeypatch.setenv("HARNESS_COPILOT_GATEWAY", "true")
    resolve = guard.wrap_resolve_gateway_config(lambda: "gateway-config")

    with pytest.raises(RuntimeError, match="not supported on Windows"):
        resolve()


def test_windows_resolves_no_gateway_when_none_is_requested(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(guard, "IS_WINDOWS", True)
    monkeypatch.setenv("HARNESS_COPILOT_GATEWAY", "")

    assert guard.wrap_resolve_gateway_config(lambda: None)() is None


def test_other_platforms_pass_the_gateway_through(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard, "IS_WINDOWS", False)
    monkeypatch.setenv("HARNESS_COPILOT_GATEWAY", "true")

    assert guard.wrap_resolve_gateway_config(lambda: "gateway-config")() == "gateway-config"


def test_windows_reports_no_default_databricks_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard, "IS_WINDOWS", True)

    assert guard.wrap_default_provider(lambda config=None: "provider")({}) is None


def test_other_platforms_keep_the_default_databricks_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(guard, "IS_WINDOWS", False)

    assert guard.wrap_default_provider(lambda config=None: "provider")({}) == "provider"
