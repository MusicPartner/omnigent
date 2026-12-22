"""Fork guards for the Windows test triage: product fixes and test-environment helpers."""

from __future__ import annotations

import subprocess
import sys

import pytest

from omnigent.harnesses.pi_native import credentials
from omnigent.server.auth import workspace_sharing_blocked
from tests import _fork_platform_markers as markers


@pytest.mark.parametrize(
    "workspace,blocked",
    [
        ("/", True),
        ("/root", True),
        ("/home/alice", True),
        ("/home/alice/", True),
        ("/Users/bob", True),
        ("/var/home/carol", True),
        ("/home/alice/project", False),
        ("/workspace", False),
        ("", False),
        (None, False),
    ],
)
def test_workspace_sharing_blocked_uses_posix_path_shape(
    workspace: str | None, blocked: bool
) -> None:
    """A runner's home is recognised by its POSIX path on every server host."""
    assert workspace_sharing_blocked(workspace) is blocked


def test_run_auth_command_returns_none_for_undecodable_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Output that is not UTF-8 is a failed token mint, not an AttributeError."""
    code = "import sys; sys.stdout.buffer.write(b'\\xff\\xfe')"
    monkeypatch.setattr(
        credentials, "default_shell_argv", lambda _command: [sys.executable, "-c", code]
    )

    assert credentials._run_auth_command("ignored") is None


def test_run_auth_command_returns_the_stripped_token(monkeypatch: pytest.MonkeyPatch) -> None:
    code = "print('  token-value  ')"
    monkeypatch.setattr(
        credentials, "default_shell_argv", lambda _command: [sys.executable, "-c", code]
    )

    assert credentials._run_auth_command("ignored") == "token-value"


def test_ambient_runner_env_is_scrubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in markers._AMBIENT_RUNNER_ENV:
        monkeypatch.setenv(name, "stamped")

    markers.scrub_ambient_runner_env(monkeypatch)

    import os

    assert all(name not in os.environ for name in markers._AMBIENT_RUNNER_ENV)


@pytest.mark.parametrize(
    ("features", "kept"),
    [
        ({"unattended_sessions": False, "spaces": False}, {"spaces": False}),
        ({"unattended_sessions": True}, {"unattended_sessions": True}),
        ({"a_new_upstream_flag": False}, {"a_new_upstream_flag": False}),
    ],
    ids=["off", "on", "another-flag"],
)
def test_only_an_unlisted_fork_flag_that_is_off_leaves_a_flag_map(
    features: dict[str, bool], kept: dict[str, bool]
) -> None:
    markers.drop_unlisted_fork_flags(features)

    assert features == kept


def test_gate_toolchain_probe_is_missing_without_jq(monkeypatch: pytest.MonkeyPatch) -> None:
    markers.posix_shell_gate_toolchain_missing.cache_clear()
    monkeypatch.setattr(markers.shutil, "which", lambda _name: None)
    try:
        assert markers.posix_shell_gate_toolchain_missing() is True
    finally:
        markers.posix_shell_gate_toolchain_missing.cache_clear()


def test_gate_toolchain_probe_follows_the_bash_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    markers.posix_shell_gate_toolchain_missing.cache_clear()
    monkeypatch.setattr(markers.shutil, "which", lambda _name: "jq")
    try:
        for code, missing in ((0, False), (1, True)):
            markers.posix_shell_gate_toolchain_missing.cache_clear()
            monkeypatch.setattr(
                markers.subprocess,
                "run",
                lambda *_a, _code=code, **_k: subprocess.CompletedProcess([], _code),
            )
            assert markers.posix_shell_gate_toolchain_missing() is missing
    finally:
        markers.posix_shell_gate_toolchain_missing.cache_clear()


def test_geteuid_shim_gives_a_non_root_id_only_inside_the_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    monkeypatch.delattr(os, "geteuid", raising=False)

    with markers.windows_geteuid_shim():
        assert os.geteuid() != 0
    assert not hasattr(os, "geteuid")


def test_geteuid_shim_leaves_a_real_geteuid_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)

    with markers.windows_geteuid_shim():
        assert os.geteuid() == 0
    assert os.geteuid() == 0


@pytest.mark.parametrize("found", [True, False])
def test_git_bash_probe_follows_the_status_line_lookup(
    monkeypatch: pytest.MonkeyPatch, found: bool
) -> None:
    from omnigent.harnesses.claude_native import windows_hooks

    def lookup(_command: str) -> list[str]:
        if not found:
            raise FileNotFoundError("Claude status-line chaining requires Git Bash")
        return ["bash", "-c", _command]

    monkeypatch.setattr(windows_hooks, "status_shell_command", lookup)
    markers.git_bash_missing.cache_clear()
    try:
        assert markers.git_bash_missing() is (not found)
    finally:
        markers.git_bash_missing.cache_clear()
