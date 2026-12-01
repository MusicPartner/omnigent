"""Windows-only ACP CLI harness spawn-env behavior."""

from __future__ import annotations

import pytest

from omnigent.acp_cli_harnesses import ACP_CLI_HARNESSES
from omnigent.runtime.workflow import _build_acp_cli_spawn_env
from tests.test_acp_cli_harnesses import _FAKE_ROW, _spec


def test_spawn_env_uses_native_windows_shell_quoting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.native import shell as native_shell

    monkeypatch.setitem(ACP_CLI_HARNESSES, "fakecli", _FAKE_ROW)
    monkeypatch.setenv("OMNIGENT_FAKECLI_PATH", r"C:\Program Files\Omnigent\fakecli.exe")
    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)

    env = _build_acp_cli_spawn_env(_spec("fakecli"), harness="fakecli")

    assert env["HARNESS_ACP_COMMAND"] == '"C:/Program Files/Omnigent/fakecli.exe" agent stdio'
