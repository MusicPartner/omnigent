"""Temp and program folders join the Windows passthrough that session environments share.

Upstream passes TEMP/TMP to runners on every platform (``tests/host/test_connect.py``).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnigent._platform import IS_WINDOWS, WINDOWS_ENV_PASSTHROUGH


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows temp-dir passthrough")
@pytest.mark.parametrize(
    "name", ["TEMP", "TMP", "ProgramData", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"]
)
def test_a_windows_session_keeps_the_temp_and_program_folders(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.host.connect import _RUNNER_ENV_ALLOWLIST
    from omnigent.inner.agent_env import clean_agent_env

    monkeypatch.setenv(name, "C:\\folder")
    assert name.upper() in _RUNNER_ENV_ALLOWLIST
    assert clean_agent_env()[name.upper()] == "C:\\folder"


@pytest.mark.windows_only
def test_every_process_of_a_session_uses_the_same_user_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pool worker imports the bridge with the host's variables, the hooks get the session's."""
    from omnigent._platform import stable_user_id
    from omnigent.host.connect import _build_runner_env

    for name in ("LOGNAME", "USER", "LNAME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("USERNAME", "somebody")
    host_folder = stable_user_id()
    session = _build_runner_env(
        dict(os.environ),
        server_url="http://x",
        runner_id="r",
        binding_token="t",
        workspace=".",
        parent_pid=1,
    )
    monkeypatch.delenv("USERNAME")
    assert stable_user_id() != host_folder
    monkeypatch.setenv("USERNAME", session["USERNAME"])
    assert stable_user_id() == host_folder


@pytest.mark.parametrize(
    "name", ["COPILOT_HOME", "OMNIGENT_COPILOT_PATH", "COPILOT_CUSTOM_INSTRUCTIONS_DIRS"]
)
def test_a_runner_gets_the_persons_copilot_variables(name: str, tmp_path: Path) -> None:
    from omnigent.host.connect import _build_runner_env

    value = str(tmp_path / "copilot")
    runner = _build_runner_env(
        {name: value},
        server_url="http://x",
        runner_id="r",
        binding_token="t",
        workspace=".",
        parent_pid=1,
    )
    assert runner[name] == value


@pytest.mark.skipif(IS_WINDOWS, reason="POSIX passthrough")
def test_posix_passthrough_gains_no_windows_temp_names() -> None:
    assert not {"TEMP", "TMP", "PROGRAMFILES", "USERNAME"} & set(WINDOWS_ENV_PASSTHROUGH)
