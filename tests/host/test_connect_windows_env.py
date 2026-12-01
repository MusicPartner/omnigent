"""TEMP/TMP reach the runner on Windows; the POSIX allowlist is unchanged."""

from __future__ import annotations

import pytest

from omnigent._platform import IS_WINDOWS, WINDOWS_ENV_PASSTHROUGH
from omnigent.host.connect import _build_runner_env


def _runner_env() -> dict[str, str]:
    return _build_runner_env(
        {"TEMP": r"C:\temp\a", "TMP": r"C:\temp\b", "PATH": "x"},
        server_url="http://127.0.0.1:1",
        runner_id="runner",
        binding_token="token",
        workspace=".",
        parent_pid=1,
    )


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows temp-dir passthrough")
def test_windows_runner_receives_host_temp_dirs() -> None:
    env = _runner_env()

    assert env["TEMP"] == r"C:\temp\a"
    assert env["TMP"] == r"C:\temp\b"


@pytest.mark.skipif(IS_WINDOWS, reason="POSIX allowlist")
def test_posix_runner_env_gains_no_windows_temp_names() -> None:
    env = _runner_env()

    assert "TEMP" not in env
    assert "TMP" not in env
    assert not {"TEMP", "TMP"} & set(WINDOWS_ENV_PASSTHROUGH)
