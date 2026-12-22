"""Contracts for the environment helper's ``launch`` operation.

``launch`` runs a literal argv without a shell, which Windows callers use to
avoid ``cmd.exe`` quoting. These cases live beside the shared helper tests so
the upstream module can stay unchanged.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from omnigent.inner.datamodel import OSEnvSandboxSpec, OSEnvSpec
from omnigent.inner.os_env import _handle_helper_request, create_os_environment
from omnigent.inner.sandbox import SandboxPolicy


def _inactive_policy() -> SandboxPolicy:
    """A ``sandbox.type: none`` policy, matching the shared helper tests."""
    return SandboxPolicy(
        backend_type="none",
        active=False,
        read_roots=None,
        write_roots=[],
        write_files=[],
        allow_network=True,
    )


def test_launch_helper_preserves_argv_cwd_and_child_environment(tmp_path: Path) -> None:
    argv = [r"C:\\Program Files\\Python\\python.exe", "-c", 'print("├à & | ^ % ! >")']
    env = {"PATH": "child-path", "PROBE": "kept"}
    completed = subprocess.CompletedProcess(argv, 0, stdout="probe", stderr="")
    with (
        patch("omnigent.inner.os_env._child_shell_env", return_value=env),
        patch("omnigent.inner.os_env.run_isolated", return_value=completed) as run,
    ):
        result = _handle_helper_request(
            request={"op": "launch", "argv": argv},
            cwd=tmp_path,
            shell_path="cmd.exe",
            sandbox=_inactive_policy(),
        )

    run.assert_called_once_with(
        argv,
        cwd=str(tmp_path),
        env=env,
        stdin=subprocess.DEVNULL,
        text=True,
        capture_output=True,
        timeout=120,
    )
    assert result["stdout"] == "probe"
    assert result["exit_code"] == 0
    assert result["shell"] is None


@pytest.mark.parametrize("argv", [[], [""], ["python", None], "python -c probe"])
def test_launch_helper_rejects_invalid_argv(tmp_path: Path, argv: object) -> None:
    result = _handle_helper_request(
        request={"op": "launch", "argv": argv},
        cwd=tmp_path,
        shell_path="cmd.exe",
        sandbox=_inactive_policy(),
    )
    assert "error" in result


@pytest.mark.parametrize(
    ("request_fields", "error"),
    [
        ({"op": "launch", "argv": ["no-such-program"]}, "Failed to run command: "),
        ({"op": "launch", "argv": ["probe"], "timeout": 0}, "timeout must be >= 1"),
        ({"op": "launch", "argv": ["probe"], "max_output": 0}, "max_output must be >= 1"),
        ({"op": "shell", "command": "probe"}, "Failed to run shell command: "),
    ],
)
def test_launch_shares_the_shell_limits_and_names_its_own_failure(
    tmp_path: Path, request_fields: dict[str, object], error: str
) -> None:
    with patch("omnigent.inner.os_env.run_isolated", side_effect=FileNotFoundError("missing")):
        result = _handle_helper_request(
            request=request_fields, cwd=tmp_path, shell_path="cmd.exe", sandbox=_inactive_policy()
        )

    assert set(result) == {"error"}
    assert result["error"].startswith(error)


async def test_launch_command_routes_through_environment_helper(tmp_path: Path) -> None:
    os_env = create_os_environment(
        OSEnvSpec(type="caller_process", cwd=str(tmp_path), sandbox=OSEnvSandboxSpec(type="none"))
    )
    assert os_env is not None
    argv = [r"C:\\Program Files\\Python\\python.exe", "-c", 'print("probe")']
    with patch.object(os_env._helper, "request", Mock(return_value={"exit_code": 0})) as request:
        result = await os_env.launch_command(argv, timeout=7, max_output=55)
    os_env.close()

    assert result == {"exit_code": 0}
    request.assert_called_once_with({"op": "launch", "argv": argv, "timeout": 7, "max_output": 55})
