"""Windows guard for the Databricks Copilot gateway."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnigent.errors import OmnigentError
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


@pytest.mark.parametrize("windows", [True, False], ids=["windows", "other"])
def test_a_selected_model_provider_is_refused_only_on_windows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, windows: bool
) -> None:
    """The provider route mints its token with `sh`: Windows refuses it and reports it unready."""
    from omnigent.onboarding.copilot_auth import copilot_selected_provider
    from omnigent.onboarding.harness_readiness import _harness_availability_core

    monkeypatch.setattr(guard, "IS_WINDOWS", windows)
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    provider = {
        "kind": "gateway",
        "openai": {"base_url": "https://llm.example.com/v1", "api_key_ref": "env:ROUTER_KEY"},
    }
    config = {
        "providers": {"router": provider},
        "copilot": {"backend": "provider", "provider": "router"},
    }
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(config))

    monkeypatch.setenv("HARNESS_COPILOT_PROVIDER_BASE_URL", "https://llm.example.com/v1")
    resolve = guard.wrap_resolve_provider_config(lambda: "provider-config")
    if windows:
        with pytest.raises(OmnigentError, match="not supported on Windows"):
            copilot_selected_provider()
        with pytest.raises(RuntimeError, match="not supported on Windows"):
            resolve()
        assert _harness_availability_core("copilot") is False
    else:
        assert copilot_selected_provider().name == "router"
        assert resolve() == "provider-config"
        assert _harness_availability_core("copilot") is True


def test_windows_reports_no_default_databricks_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard, "IS_WINDOWS", True)

    assert guard.wrap_default_provider(lambda config=None: "provider")({}) is None


def test_other_platforms_keep_the_default_databricks_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(guard, "IS_WINDOWS", False)

    assert guard.wrap_default_provider(lambda config=None: "provider")({}) == "provider"
