"""Windows-only ACP CLI harness spawn-env behavior."""

from __future__ import annotations

import dataclasses
import json
import shlex
from pathlib import PurePosixPath

import pytest

from omnigent.acp_cli_harnesses import ACP_CLI_HARNESSES
from omnigent.inner.datamodel import OSEnvSandboxSpec, OSEnvSpec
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


def test_login_command_uses_native_windows_shell_quoting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.native import shell as native_shell

    install = dataclasses.replace(
        _FAKE_ROW.install, login_args=("login", "--profile", "work account")
    )
    row = dataclasses.replace(_FAKE_ROW, install=install)
    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)

    assert row.login_command == 'fakecli login --profile "work account"'

    monkeypatch.setattr(native_shell, "IS_WINDOWS", False)

    assert row.login_command == "fakecli login --profile 'work account'"


def test_spawn_env_forwards_a_posix_cwd_sandbox_and_quotes_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A POSIX session cwd is forwarded unchanged, even from a Windows runner."""
    monkeypatch.setitem(ACP_CLI_HARNESSES, "fakecli", _FAKE_ROW)
    monkeypatch.delenv("OMNIGENT_FAKECLI_PATH", raising=False)
    monkeypatch.setattr(
        "omnigent._platform.resolve_cli_binary",
        lambda name, **k: "/opt/fake cli/fakecli" if name == "fakecli" else None,
    )
    os_env = OSEnvSpec(
        type="caller_process",
        cwd=None,
        sandbox=OSEnvSandboxSpec(type="omnibox"),
        fork=False,
    )
    env = _build_acp_cli_spawn_env(
        _spec("fakecli", os_env=os_env), harness="fakecli", cwd=PurePosixPath("/work/space")
    )

    assert shlex.split(env["HARNESS_ACP_COMMAND"]) == [
        "/opt/fake cli/fakecli",
        "agent",
        "stdio",
    ]
    assert env["HARNESS_ACP_NAME"] == "Fake CLI"
    assert env["HARNESS_ACP_CWD"] == "/work/space"
    expected_os_env = dataclasses.asdict(os_env)
    expected_os_env["sandbox"].pop("docker_build")
    assert json.loads(env["HARNESS_ACP_OS_ENV"]) == expected_os_env
    assert "HARNESS_ACP_MODEL" not in env
