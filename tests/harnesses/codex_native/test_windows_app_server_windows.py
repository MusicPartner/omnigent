"""Windows leaf helpers for the native Codex app-server."""

from __future__ import annotations

from types import SimpleNamespace

from omnigent.harnesses.codex_native import windows_app_server


def test_sandbox_override_replaces_previous_value() -> None:
    server = SimpleNamespace(config_overrides=["a=1"])
    windows_app_server.apply_windows_sandbox_override(server, "elevated")
    assert server.config_overrides == ["a=1", 'windows.sandbox="elevated"']
    windows_app_server.apply_windows_sandbox_override(server, "unelevated")
    assert server.config_overrides == ["a=1", 'windows.sandbox="unelevated"']
    windows_app_server.apply_windows_sandbox_override(server, None)
    assert server.config_overrides == ["a=1"]
