"""Windows leaf helpers for the native Codex app-server."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent.harnesses.codex_native import windows_app_server
from omnigent.inner import codex_windows
from omnigent.native import shell as native_shell
from tests.harnesses.codex_native.test_codex_native_logging_env import (
    test_app_server_start_respects_logging_opt_in_and_operator_passthrough as logging_test,
)


@pytest.mark.parametrize(
    "enabled,host_filter,operator_passthrough",
    [
        (False, None, False),
        (False, "off", False),
        (True, None, False),
        (True, "off", False),
        (False, "off", True),
    ],
)
async def test_logging_settings_reach_the_app_server_as_upstream_sets_them(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
    host_filter: str | None,
    operator_passthrough: bool,
) -> None:
    """Upstream's test, without the one variable set that a Windows start adds on purpose."""
    monkeypatch.setattr(windows_app_server, "use_session_temp", lambda env, codex_home: None)
    await logging_test(tmp_path, monkeypatch, enabled, host_filter, operator_passthrough)


def test_sandbox_override_replaces_previous_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_shell, "IS_WINDOWS", False)
    server = SimpleNamespace(config_overrides=["a=1"], env={"TEMP": "shared"})
    windows_app_server.apply_windows_sandbox_override(server, "elevated")
    assert server.config_overrides == ["a=1", 'windows.sandbox="elevated"']
    windows_app_server.apply_windows_sandbox_override(server, "unelevated")
    assert server.config_overrides == ["a=1", 'windows.sandbox="unelevated"']
    windows_app_server.apply_windows_sandbox_override(server, None)
    assert server.config_overrides == ["a=1"]
    assert server.env == {"TEMP": "shared"}


@pytest.mark.skipif(os.name != "nt", reason="Windows folder rights and file locks")
def test_a_start_gives_the_session_its_own_temp_folder(tmp_path: Path) -> None:
    home = tmp_path / "codex-home"
    home.mkdir()
    server = SimpleNamespace(config_overrides=[], env={"TEMP": "shared"}, codex_home=home)
    try:
        windows_app_server.apply_windows_sandbox_override(server, None)
    finally:
        codex_windows.release_session_temp(home)
    temp = str(tmp_path / "codex-home-tmp")
    assert server.env == {"TEMP": temp, "TMP": temp, "TMPDIR": temp}
    assert os.path.isdir(temp)
