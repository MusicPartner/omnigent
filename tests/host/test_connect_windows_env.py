"""Temp and program folders join the Windows passthrough that session environments share.

Upstream passes TEMP/TMP to runners on every platform (``tests/host/test_connect.py``).
"""

from __future__ import annotations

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


@pytest.mark.skipif(IS_WINDOWS, reason="POSIX passthrough")
def test_posix_passthrough_gains_no_windows_temp_names() -> None:
    assert not {"TEMP", "TMP", "PROGRAMFILES"} & set(WINDOWS_ENV_PASSTHROUGH)
