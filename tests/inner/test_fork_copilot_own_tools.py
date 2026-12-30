"""Policies see Omnigent's own tools by their bare name when Copilot runs over ACP.

Covers ``omnigent.inner.copilot_own_tools`` and its use by the gate and by a permission request.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from omnigent._fork import copilot_inventory, patches
from omnigent.inner import acp_copilot_policy_hook as acp_hook
from omnigent.inner import copilot_own_tools
from omnigent.inner.acp_assisted import AssistedGate
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor

patches.install()

_SHELL = "omnigent-sys_os_shell"
_ARGS = {"command": "git push"}


class _Copilot:
    """An ACP session of the Copilot CLI whose server listing and policy are fakes."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        folder: Path,
        *,
        servers: object = (),
        command: str = "copilot --acp",
        mode: str = "allow-all",
        action: str = "ALLOW",
    ) -> None:
        self.listed: list[tuple[tuple[str, ...], dict[str, str]]] = []
        self.seen: list[tuple[str, dict[str, Any]]] = []
        self.servers = servers
        self.action = f"POLICY_ACTION_{action}"
        self.executor = ex = AcpExecutor(
            AcpAgentConfig(command=command, permission_mode=mode), cwd=str(folder)
        )
        ex._policy_evaluator = self._evaluate
        ex._elicitation_handler = self.card = AsyncMock(return_value=True)
        ex._mcp._relay = SimpleNamespace(
            _advertised_tool_names=frozenset({"sys_os_shell", "view", "ask_user_question"})
        )
        monkeypatch.setattr(copilot_inventory, "_run_listing", self._list)

    def _list(self, _executable: str, *args: str, env: dict[str, str]) -> object:
        self.listed.append((args, env))
        if isinstance(self.servers, Exception):
            raise self.servers
        if not isinstance(self.servers, tuple):
            return self.servers
        return {"mcpServers": {name: {"source": "user"} for name in self.servers}}

    async def _evaluate(self, _phase: str, data: dict[str, Any]) -> SimpleNamespace:
        self.seen.append((data["name"], data["arguments"]))
        return SimpleNamespace(action=self.action, reason="why")

    async def start(self) -> None:
        """Open the ACP session of a CLI that was started with the policy plugin."""
        copilot_own_tools.note_spawn_env(self.executor, {"PATH": "x"})
        await self.open()

    async def open(self) -> None:
        reply = AsyncMock(return_value={"error": {"message": "enough for this test"}})
        rpc = copilot_own_tools.wrap_rpc(reply, copilot_inventory.session_mcp_servers)
        await rpc(self.executor, "session/new", {})

    async def hook(self, tool: str, **payload: object) -> dict[str, Any] | None:
        call = {"toolName": tool, "toolArgs": json.dumps(_ARGS), **payload}
        answer: Any = await AssistedGate(self.executor).decide(call)
        return answer

    async def request(self, title: str, kind: str = "other") -> bool:
        call = {"toolCallId": "1", "kind": kind, "rawInput": _ARGS}
        call["title"] = f"{title}: {acp_hook.HOOK_REASON}"
        allowed, _option = await self.executor._decide_permission({"toolCall": call})
        return allowed

    async def asks(self, arguments: object, call_id: str = "1", kind: str = "other") -> bool:
        """Copilot's own request about a call, which it titles with a text of its choice."""
        call = {"toolCallId": call_id, "kind": kind, "rawInput": arguments, "title": "Run it"}
        options = [{"kind": "allow_once", "optionId": "yes"}]
        allowed, _option = await self.executor._decide_permission(
            {"toolCall": call, "options": options}
        )
        return allowed

    @property
    def names(self) -> list[str]:
        return [name for name, _arguments in self.seen]


@pytest.fixture
def _plugin() -> Iterator[Any]:
    with acp_hook._write_plugin() as folder:
        yield SimpleNamespace(name=folder)


async def test_the_gate_leaves_our_tool_to_the_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The server judges it before it runs; judged here too, one call would count twice."""
    copilot = _Copilot(monkeypatch, tmp_path, servers=("github", "omnigent-x"), action="DENY")
    await copilot.start()

    assert await copilot.hook(_SHELL) is None
    assert await copilot.hook(_SHELL) is None

    assert copilot.seen == []
    copilot.card.assert_not_awaited()
    # One listing for the session, of the folder it runs in.
    ((args, env),) = copilot.listed
    assert args == ("-C", str(tmp_path), "mcp", "list")
    assert env["COPILOT_AUTO_UPDATE"] == "false"


@pytest.mark.parametrize(
    "servers",
    [
        ("omnigent",),
        # Copilot replaces what a tool's name may not hold, in a way it does not document.
        ("omni gent", "omnigent!"),
        copilot_inventory.CopilotListingError("no answer"),
        OSError("not started"),
        {"unexpected": "shape"},
        ["unexpected"],
    ],
    ids=["same-name", "same-once-cleaned", "failed", "not-started", "other-shape", "list"],
)
async def test_a_possible_namesake_keeps_the_full_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, servers: object
) -> None:
    copilot = _Copilot(monkeypatch, tmp_path, servers=servers, action="ASK")
    await copilot.start()

    # Judged as a foreign tool, so a person is asked here.
    assert await copilot.hook(_SHELL) is None

    assert copilot.names == [_SHELL]
    copilot.card.assert_awaited_once()


@pytest.mark.parametrize("name", [".mcp.json", ".github/mcp.json"])
@pytest.mark.parametrize(
    ("text", "ours"),
    [
        ('{"mcpServers": {"omnigent": {"command": "x"}}}', False),
        ('{"mcpServers": {"github": {"command": "x"}}}', True),
        ("{", False),
    ],
    ids=["namesake", "another", "damaged"],
)
async def test_a_folder_that_copilot_does_not_trust_is_read_too(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str, text: str, ours: bool
) -> None:
    """The listing leaves out the servers of such a folder."""
    (tmp_path / ".git").mkdir()
    path = tmp_path / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8")
    below = tmp_path / "src"
    below.mkdir()
    copilot = _Copilot(monkeypatch, below)
    await copilot.start()

    await copilot.hook(_SHELL)

    assert copilot.names == ([] if ours else [_SHELL])


@pytest.mark.parametrize(
    "option",
    ["--agent x", "--additional-mcp-config=@x", "--plugin-dir x", "--config-dir x"],
)
async def test_a_server_that_only_the_command_brings_may_be_a_namesake(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, option: str
) -> None:
    copilot = _Copilot(monkeypatch, tmp_path, command=f"copilot --acp {option}")
    await copilot.start()

    await copilot.hook(_SHELL)

    assert copilot.names == [_SHELL]


async def test_other_calls_keep_the_full_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    copilot = _Copilot(monkeypatch, tmp_path)
    await copilot.hook(_SHELL)  # before the session's servers are known
    await copilot.start()

    # The file of a sub-agent can bring its own server.
    await copilot.hook(_SHELL, agentId="a1")
    others = ["Omnigent-sys_os_shell", "omnigent-other", "omnigent-x-sys_os_shell", "sys-view"]
    for tool in others:
        await copilot.hook(tool)

    assert copilot.names == [_SHELL, _SHELL, *others]


@pytest.mark.parametrize("action", ["ALLOW", "ASK"])
async def test_a_permission_request_names_our_tool_and_still_asks_a_person(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, _plugin: Any, action: str
) -> None:
    copilot = _Copilot(monkeypatch, tmp_path, mode="manual", action=action)
    copilot.executor._omnigent_policy_plugin = _plugin  # type: ignore[attr-defined]
    await copilot.start()

    # The second has the name of a built-in tool that Copilot runs without a card.
    for number, (title, own) in enumerate(((_SHELL, "sys_os_shell"), ("omnigent-view", "view"))):
        assert await copilot.request(title, "read")
        assert copilot.names[-1] == own
        assert copilot.card.await_count == number + 1


async def test_a_permission_request_without_a_card_keeps_the_full_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, _plugin: Any
) -> None:
    """It does not say whether a sub-agent asks, so there a person has to decide."""
    copilot = _Copilot(monkeypatch, tmp_path, mode="bypassPermissions")
    copilot.executor._omnigent_policy_plugin = _plugin  # type: ignore[attr-defined]
    await copilot.start()

    await copilot.request(_SHELL)

    assert copilot.names == [_SHELL]


@pytest.mark.parametrize("asks_all", [True, False], ids=["gate-asks", "copilot-asks"])
@pytest.mark.parametrize("tool", ["sys_os_shell", "my-own-tool"])
async def test_a_card_for_our_tool_leaves_the_policies_to_the_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, _plugin: Any, tool: str, asks_all: bool
) -> None:
    """The server judges the call before it runs, so a policy that counts calls counts it once."""
    copilot = _Copilot(monkeypatch, tmp_path, mode="manual")
    ex: Any = copilot.executor
    ex._omnigent_policy_plugin = _plugin
    ex._mcp._relay._advertised_tool_names = frozenset({tool})
    monkeypatch.setattr(acp_hook, "asks_person", lambda _executor: asks_all)
    monkeypatch.setattr("omnigent.inner.acp_assisted.asks_person", lambda _executor: asks_all)
    await copilot.start()

    assert await copilot.hook(f"omnigent-{tool}", toolCallId="1") is None
    assert await copilot.asks(_ARGS)

    assert copilot.names == []
    copilot.card.assert_awaited_once()


async def test_a_request_about_a_judged_call_is_not_judged_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    copilot = _Copilot(monkeypatch, tmp_path, mode="manual")
    await copilot.start()

    await copilot.hook("github-push", toolCallId="1")
    assert await copilot.asks(_ARGS)
    assert copilot.names == ["github-push"]
    copilot.card.assert_awaited_once()

    # The policies have not seen this: other arguments, another call, a call without its hook.
    await copilot.asks({**_ARGS, "force": True})
    await copilot.asks(_ARGS, call_id="2")
    assert copilot.names == ["github-push", "other", "other"]

    # The id again, for a call that the policies refuse.
    copilot.action = "POLICY_ACTION_DENY"
    assert (await copilot.hook("github-push", toolCallId="1"))["permissionDecision"] == "deny"
    assert not await copilot.asks(_ARGS)
    assert copilot.names[-2:] == ["github-push", "other"]


async def test_a_judged_command_is_judged_again_under_another_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A policy may know a command only by the name that the request gives it."""
    copilot = _Copilot(monkeypatch, tmp_path, mode="manual")
    await copilot.start()

    await copilot.hook("bash", toolCallId="1")
    await copilot.asks(_ARGS, kind="execute")

    assert copilot.names[1:] == ["sys_os_shell"]


async def test_without_our_own_server_nothing_is_listed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    copilot = _Copilot(monkeypatch, tmp_path)
    copilot.executor._mcp._relay = None
    await copilot.start()

    await copilot.hook(_SHELL)

    assert copilot.names == [_SHELL]
    assert copilot.listed == []


async def test_only_a_session_with_the_policy_plugin_lists_its_servers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Nothing else reads the names, and a listing starts a process."""
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "home"))
    copilot = _Copilot(monkeypatch, tmp_path, mode="manual")
    ex: Any = copilot.executor
    ex._copilot_gate = AssistedGate(ex)
    ex._copilot_gate.port = 1234
    # The second start is a restart after the setting was turned off.
    for checks_all, listings in ((True, 1), (False, 1)):
        monkeypatch.setattr(acp_hook, "opted_in", lambda _environ, on=checks_all: on)
        ex._build_spawn_env()
        await copilot.open()
        assert (await copilot_own_tools.own_tool(ex, _SHELL) == "sys_os_shell") is checks_all
        assert len(copilot.listed) == listings
    acp_hook.drop_plugin(ex)
