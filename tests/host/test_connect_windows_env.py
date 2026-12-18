"""TEMP/TMP join the Windows passthrough that agent and tool environments share.

Upstream passes TEMP/TMP to runners on every platform (``tests/host/test_connect.py``).
"""

from __future__ import annotations

import pytest

from omnigent._platform import IS_WINDOWS, WINDOWS_ENV_PASSTHROUGH


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows temp-dir passthrough")
def test_windows_passthrough_includes_temp_dirs() -> None:
    assert {"TEMP", "TMP"} <= set(WINDOWS_ENV_PASSTHROUGH)


@pytest.mark.skipif(IS_WINDOWS, reason="POSIX passthrough")
def test_posix_passthrough_gains_no_windows_temp_names() -> None:
    assert not {"TEMP", "TMP"} & set(WINDOWS_ENV_PASSTHROUGH)
