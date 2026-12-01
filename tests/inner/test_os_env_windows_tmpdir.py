"""An unsandboxed Windows helper still receives its config through a private tmpdir."""

from __future__ import annotations

import asyncio

import pytest

from omnigent._platform import IS_WINDOWS
from omnigent.inner.datamodel import OSEnvSandboxSpec, OSEnvSpec
from omnigent.inner.os_env import create_os_environment


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows has no pass_fds config pipe")
def test_windows_unsandboxed_helper_reads_config_from_private_tmpdir() -> None:
    os_env = create_os_environment(
        OSEnvSpec(type="caller_process", sandbox=OSEnvSandboxSpec(type="none"))
    )
    assert os_env is not None
    try:
        result = asyncio.run(os_env.shell("echo helper-ready"))
        tmpdir = os_env._helper._tmpdir
        assert tmpdir is not None
        assert tmpdir.is_dir()
        # The helper consumes and unlinks its config file on startup.
        assert not (tmpdir / "helper-config.json").exists()
    finally:
        os_env.close()

    assert "helper-ready" in result.get("stdout", "")
