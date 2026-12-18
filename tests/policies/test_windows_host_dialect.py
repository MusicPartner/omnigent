"""Fork tests: sys_os_shell is analysed in the dialect its host runs."""

from __future__ import annotations

import types

import pytest

from omnigent.policies import windows_host_dialect
from omnigent.policies.builtins.orchestration import blast_radius
from omnigent.policies.windows_shell import uses_powershell_syntax
from omnigent.server import windows_host_shell

_VARIABLES = '$n = 3; foreach ($i in 1..$n) { $i }; Write-Output "COUNT=$n"'


def _verdict(command: str, conversation_id: str) -> dict[str, str] | None:
    event = {
        "type": "tool_call",
        "data": {"name": "sys_os_shell", "arguments": {"command": command}},
        "context": {"conversation_id": conversation_id},
    }
    return blast_radius()(event, {})


@pytest.fixture
def server_side(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(windows_host_dialect, "_sessions", {})


@pytest.mark.usefixtures("server_side")
def test_a_powershell_host_session_reads_variables_as_powershell() -> None:
    windows_host_dialect.record("conv_ps", True)

    allowed = _verdict(_VARIABLES, "conv_ps")
    denied = _verdict("Remove-Item -Recurse -Force C:\\", "conv_ps")

    assert allowed is None or allowed["result"] == "ALLOW"
    assert denied is not None and denied["result"] == "DENY"


@pytest.mark.usefixtures("server_side")
def test_a_bash_session_reads_the_command_as_bash() -> None:
    windows_host_dialect.record("conv_bash", False)

    # In bash ``$x`` names the command, which the upstream policy judges; PowerShell
    # would run the Remove-Item and deny it.
    verdict = _verdict("$x = Remove-Item -Recurse -Force C:\\Windows", "conv_bash")

    assert verdict is None or verdict["result"] == "ALLOW"


@pytest.mark.usefixtures("server_side")
@pytest.mark.parametrize(
    ("command", "expected"),
    [
        # Denied when read as PowerShell, so denied when the host shell is unknown.
        ('& "git" push --force', "DENY"),
        ("g`it push --force", "DENY"),
        ("1..2 | % { git push --force }", "DENY"),
        ("$x = Remove-Item -Recurse -Force C:\\Windows", "DENY"),
        ("$a='push','--force'; git @a", "DENY"),
        # Denied when read as bash.
        ("rm -rf /", "DENY"),
        # PowerShell spellings that only a PowerShell reading cannot analyse do not ask.
        ("grep -r SetCurrentDirectory src/", "ALLOW"),
        (_VARIABLES, "ALLOW"),
    ],
)
def test_an_unknown_host_shell_gets_the_stricter_of_both_readings(
    command: str, expected: str
) -> None:
    verdict = _verdict(command, "conv_unknown")

    assert (verdict["result"] if verdict else "ALLOW") == expected


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ('& "git" push', True),
        ("ls; & $tool", True),
        ("g`it push", True),
        ("Get-Item x | % Delete", True),
        ("gci | ForEach-Object { $_ }", True),
        ("$out = git status", True),
        ('."git" push', True),
        (["pwsh", "-c", "& tool"], True),
        ("make all & wait", False),
        ('git commit -m "a && b"', False),
        ("cat <<'EOF'\nbody\nEOF", False),
        ('[ "$x" == y ] && echo ok', False),
        (". ./env.sh", False),
    ],
)
def test_uses_powershell_syntax(command: str | list[str], expected: bool) -> None:
    assert uses_powershell_syntax(command) is expected


@pytest.mark.usefixtures("server_side")
def test_os_shell_dialect_is_unknown_until_recorded() -> None:
    event = {"context": {"conversation_id": "conv_1"}}
    assert windows_host_dialect.os_shell_dialect(event) is None
    assert windows_host_dialect.os_shell_dialect({}) is None
    windows_host_dialect.record("conv_1", False)
    assert windows_host_dialect.os_shell_dialect(event) is False
    windows_host_dialect.record("conv_1", True)
    assert windows_host_dialect.os_shell_dialect(event) is True
    assert windows_host_dialect.os_shell_runs_powershell(event)


class _Registry:
    def __init__(self, capabilities: list[str]) -> None:
        self._connection = types.SimpleNamespace(
            hello=types.SimpleNamespace(capabilities=capabilities)
        )

    def get(self, host_id: str) -> object:
        return self._connection if host_id == "host_1" else None


@pytest.mark.parametrize(
    ("os_env_type", "capabilities", "expected"),
    [
        ("caller_process", [windows_host_dialect.CAP_OS_SHELL_POWERSHELL], True),
        ("caller_process", [], False),
        ("e2b", [windows_host_dialect.CAP_OS_SHELL_POWERSHELL], False),
    ],
)
def test_server_records_powershell_only_for_a_local_shell_on_an_advertising_host(
    monkeypatch: pytest.MonkeyPatch, os_env_type: str, capabilities: list[str], expected: bool
) -> None:
    monkeypatch.setattr(windows_host_dialect, "_sessions", {})
    registry = _Registry(capabilities)
    monkeypatch.setattr(windows_host_shell, "_registry", lambda: registry)
    monkeypatch.setattr(
        "omnigent.runner.routing.routing_host_id", lambda conversation, store: "host_1"
    )
    build = windows_host_shell.wrap_build_policy_engine(lambda **kwargs: "engine")
    spec = types.SimpleNamespace(os_env=types.SimpleNamespace(type=os_env_type))

    engine = build(
        spec=spec,
        conversation_id="conv_1",
        conversation_store=object(),
        conversation=object(),
    )

    assert engine == "engine"
    assert windows_host_dialect._sessions == {"conv_1": expected}
