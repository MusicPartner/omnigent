"""Fork tests: sys_os_shell is analysed in the dialect its host runs."""

from __future__ import annotations

import types
from functools import partial
from unittest.mock import AsyncMock

import pytest

from omnigent import _platform
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.policies import windows_host_dialect
from omnigent.policies.builtins.github import github_policy
from omnigent.policies.builtins.orchestration import blast_radius
from omnigent.policies.windows_shell import uses_powershell_syntax
from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter
from omnigent.runtime.tool_events import POWERSHELL_MARK
from omnigent.server import windows_host_shell
from omnigent.server.routes._sessions.helpers import Phase, _build_evaluation_context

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


@pytest.mark.usefixtures("server_side")
@pytest.mark.parametrize("recorded", [None, False], ids=["unknown", "not-found"])
@pytest.mark.parametrize(
    ("agent", "windows", "expected"),
    [
        ("copilot --acp", True, "ASK"),
        ("copilot --acp", False, "ALLOW"),
        # Nothing says which shell another agent uses.
        ("goose acp", True, "ALLOW"),
    ],
)
async def test_a_copilot_acp_command_on_windows_is_read_as_powershell(
    monkeypatch: pytest.MonkeyPatch,
    agent: str,
    windows: bool,
    expected: str,
    recorded: bool | None,
) -> None:
    """Also while the server does not know the shell of the session's host."""
    monkeypatch.setattr(_platform, "IS_WINDOWS", windows)
    if recorded is not None:
        windows_host_dialect.record("conv_1", recorded)
    executor = AcpExecutor(AcpAgentConfig(command=agent))
    relay = AsyncMock()
    relay.evaluate_policy.return_value = types.SimpleNamespace(action="POLICY_ACTION_DENY")
    adapter = types.SimpleNamespace(_executor=executor, _current_ctx=relay)
    executor._policy_evaluator = partial(ExecutorAdapter._stable_policy_evaluator, adapter)
    arguments = {"command": "$a='push'; git $a --force"}

    await executor._decide_permission(
        {"toolCall": {"title": "Push", "kind": "execute", "rawInput": arguments}}
    )

    data = relay.evaluate_policy.await_args.args[2]
    content = _build_evaluation_context(Phase.TOOL_CALL, data, {}).content
    # Rules that a person wrote for this name and these arguments still match.
    assert (content["name"], content["arguments"]) == ("sys_os_shell", arguments)
    # A card shows what is left of the request.
    assert data == {"name": "sys_os_shell", "arguments": arguments}
    event = {"type": "tool_call", "data": content, "context": {"conversation_id": "conv_1"}}
    verdict = github_policy()(event)
    assert (verdict["result"] if verdict else "ALLOW") == expected


@pytest.mark.parametrize(
    "command",
    [
        "git 2>/dev/null push --force origin main",
        "G=git; $G push --force",
        'a=(push --force origin main); git "${a[@]}"',
        "for f in --force; do git push $f origin main; done",
    ],
)
def test_the_powershell_mark_does_not_drop_the_bash_reading(command: str) -> None:
    data = {"name": "sys_os_shell", "arguments": {"command": command}, POWERSHELL_MARK: True}
    event = {"type": "tool_call", "data": data, "context": {}}

    assert blast_radius()(event, {})["result"] == "DENY"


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


@pytest.mark.usefixtures("server_side")
@pytest.mark.parametrize("tool", sorted(windows_host_dialect.HOST_SHELL_TOOLS))
def test_a_windows_hosts_own_shell_commands_are_read_as_windows_commands(tool: str) -> None:
    windows_host_dialect.record("conv_1", True)
    event = {
        "type": "tool_call",
        "data": {"name": tool, "arguments": {"command": "rd /s /q C:\\"}},
        "context": {"conversation_id": "conv_1"},
    }
    assert blast_radius()(event, {})["result"] == "DENY"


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
        # No OS environment: an ACP agent's own commands run on the host.
        (None, [windows_host_dialect.CAP_OS_SHELL_POWERSHELL], True),
    ],
)
def test_server_records_powershell_only_for_a_local_shell_on_an_advertising_host(
    monkeypatch: pytest.MonkeyPatch,
    os_env_type: str | None,
    capabilities: list[str],
    expected: bool,
) -> None:
    monkeypatch.setattr(windows_host_dialect, "_sessions", {})
    registry = _Registry(capabilities)
    monkeypatch.setattr(windows_host_shell, "_registry", lambda: registry)
    monkeypatch.setattr(
        "omnigent.runner.routing.routing_host_id", lambda conversation, store: "host_1"
    )
    build = windows_host_shell.wrap_build_policy_engine(lambda **kwargs: "engine")
    os_env = types.SimpleNamespace(type=os_env_type) if os_env_type else None
    spec = types.SimpleNamespace(os_env=os_env)

    engine = build(
        spec=spec,
        conversation_id="conv_1",
        conversation_store=object(),
        conversation=object(),
    )

    assert engine == "engine"
    assert windows_host_dialect._sessions == {"conv_1": expected}


class _Ancestors:
    """A store that counts the ancestor rows read for a sub-agent's host."""

    def __init__(self, host_id: str = "host_1", *, broken: bool = False) -> None:
        self.reads = 0
        self.host_id = host_id
        self.broken = broken

    def lookup(self, conversation: object, store: object) -> str:
        self.reads += 1
        if self.broken:
            raise RuntimeError("db down")
        return self.host_id


def _build_for_a_sub_agent(monkeypatch: pytest.MonkeyPatch, ancestors: _Ancestors) -> None:
    registry = _Registry([windows_host_dialect.CAP_OS_SHELL_POWERSHELL])
    monkeypatch.setattr(windows_host_shell, "_registry", lambda: registry)
    monkeypatch.setattr("omnigent.runner.routing.routing_host_id", ancestors.lookup)
    windows_host_shell.wrap_build_policy_engine(lambda **kwargs: "engine")(
        spec=types.SimpleNamespace(os_env=types.SimpleNamespace(type="caller_process")),
        conversation_id="conv_child",
        conversation_store=object(),
        conversation=types.SimpleNamespace(host_id=None, workspace=None),
    )


_CHILD = {"context": {"conversation_id": "conv_child"}}


@pytest.mark.usefixtures("server_side")
def test_a_sub_agents_host_is_looked_up_once_and_only_for_a_shell_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ancestors = _Ancestors()
    _build_for_a_sub_agent(monkeypatch, ancestors)
    blast_radius()({"type": "tool_call", "data": {"name": "Read", "arguments": {}}, **_CHILD}, {})
    assert ancestors.reads == 0

    denied = _verdict("$x = Remove-Item -Recurse -Force C:\\Windows", "conv_child")

    assert denied is not None and denied["result"] == "DENY"
    assert windows_host_dialect.os_shell_dialect(_CHILD) is True
    assert ancestors.reads == 1


@pytest.mark.usefixtures("server_side")
def test_a_sub_agent_that_moved_host_gets_the_shell_of_the_new_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ancestors = _Ancestors()
    _build_for_a_sub_agent(monkeypatch, ancestors)
    assert windows_host_dialect.os_shell_dialect(_CHILD) is True
    ancestors.host_id = "host_without_powershell"
    _build_for_a_sub_agent(monkeypatch, ancestors)
    assert windows_host_dialect.os_shell_dialect(_CHILD) is False


@pytest.mark.usefixtures("server_side")
def test_a_failed_host_lookup_keeps_the_bash_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    _build_for_a_sub_agent(monkeypatch, _Ancestors(broken=True))
    assert windows_host_dialect.os_shell_dialect(_CHILD) is False


@pytest.mark.usefixtures("server_side")
def test_a_host_without_a_hello_keeps_the_bash_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_Registry, "get", lambda self, host_id: types.SimpleNamespace(hello=None))
    _build_for_a_sub_agent(monkeypatch, _Ancestors())
    assert windows_host_dialect.os_shell_dialect(_CHILD) is False
