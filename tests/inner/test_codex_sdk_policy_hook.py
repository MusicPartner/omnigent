"""The Codex SDK harness gates Codex's own tools through the executor's policy evaluator."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from omnigent._platform import IS_WINDOWS
from omnigent.errors import HarnessTransportClosedError
from omnigent.inner import codex_sdk_policy_hook as policy_hook
from omnigent.inner.codex_executor import _CodexAppServerSession
from omnigent.inner.codex_sdk_policy_hook import (
    ENDPOINT_FILE,
    HOOK_MODULE,
    CodexPolicyGate,
    ask_gate,
    attach_policy_owner,
    codex_config_errors,
    trust_policy_hooks,
)
from omnigent.inner.codex_worker import CodexWorkerLaunch
from omnigent.runner.proxy_mcp_manager import ProxyMcpManager
from omnigent.runtime.harnesses._executor_adapter import _normalize_tool_schemas
from omnigent.spec.types import AgentSpec
from omnigent.tools.manager import ToolManager

_FORCE_PUSH = {"command": "git push --force origin HEAD:main"}
_REACHABLE_WORKER = SimpleNamespace(sandboxed=False, allow_network=True, close=lambda: None)


class _Owner:
    """Stands in for the executor: the adapter-injected evaluator and approval handler."""

    def __init__(self, action: str, reason: str | None = None, approve: bool | None = None):
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.approvals: list[str] = []
        self._action = action
        self._reason = reason
        self._approve = approve
        self._elicitation_handler = self._elicit if approve is not None else None

    async def _policy_evaluator(self, phase: str, data: dict[str, object]) -> SimpleNamespace:
        self.calls.append((phase, data))
        return SimpleNamespace(action=self._action, reason=self._reason)

    async def _elicit(self, name: str, arguments: object) -> bool:
        self.approvals.append(name)
        return bool(self._approve)


def _pre_tool_use(name: str, tool_input: dict[str, object]) -> dict[str, object]:
    return {"hook_event_name": "PreToolUse", "tool_name": name, "tool_input": tool_input}


def _decision(output: dict[str, object] | None) -> tuple[str, str] | None:
    if output is None:
        return None
    specific = output["hookSpecificOutput"]
    assert isinstance(specific, dict)
    return specific["permissionDecision"], specific.get("permissionDecisionReason", "")


def test_an_allowed_call_is_left_to_codex() -> None:
    owner = _Owner("POLICY_ACTION_ALLOW")
    payload = _pre_tool_use("apply_patch", {"input": "*** Begin Patch"})

    assert asyncio.run(CodexPolicyGate(owner).decide(payload)) is None
    assert [data["name"] for _phase, data in owner.calls] == ["apply_patch"]


@pytest.mark.parametrize(("approve", "expected"), [(True, None), (False, "deny"), (None, "deny")])
def test_an_ask_verdict_waits_for_the_user_and_never_silently_allows(
    approve: bool | None, expected: str | None
) -> None:
    owner = _Owner("POLICY_ACTION_ASK", "needs review", approve=approve)

    payload = _pre_tool_use("apply_patch", {"input": "*** Begin Patch"})
    output = asyncio.run(CodexPolicyGate(owner).decide(payload))

    decision = _decision(output)
    assert (decision[0] if decision else None) == expected
    assert owner.approvals == ([] if approve is None else ["apply_patch"])


def test_omnigent_tools_are_not_evaluated_twice() -> None:
    owner = _Owner("POLICY_ACTION_DENY")

    output = asyncio.run(CodexPolicyGate(owner).decide(_pre_tool_use("sys_os_shell", {})))

    assert output is None
    assert owner.calls == []


async def test_only_tools_that_the_server_judges_are_left_to_it() -> None:
    def runner_lists(_request: httpx.Request) -> httpx.Response:
        tools = [{"name": name, "inputSchema": {}} for name in ("echo__say", "mcp__say")]
        return httpx.Response(200, json={"result": {"tools": tools}})

    transport = httpx.MockTransport(runner_lists)
    async with httpx.AsyncClient(transport=transport, base_url="http://server") as client:
        proxy = ProxyMcpManager("conv_1", client)
        from_the_runner = (await proxy._schemas_at(None, budget_s=0)).schemas
    of_every_agent = ToolManager(AgentSpec(spec_version=1, name="agent")).get_tool_schemas()
    from_the_caller = [
        {"type": "function", "function": {"name": "caller__say"}},
        {"type": "function", "name": "caller__both", "function": {"name": "caller__both"}},
        # An agent without this tool leaves the name to the caller's own.
        {"type": "function", "function": {"name": "web_fetch"}},
    ]
    tools = _normalize_tool_schemas([*from_the_runner, *of_every_agent, *from_the_caller])
    owner = _Owner("POLICY_ACTION_ALLOW")
    gate = CodexPolicyGate(owner)
    # ``mcp__say`` could also be a tool that Codex runs itself.
    only_by_the_hook = ["mcp__say", "caller__say", "caller__both", "web_fetch"]

    async def judged_by_the_hook() -> list[object]:
        owner.calls.clear()
        for name in ("echo__say", "load_skill", *only_by_the_hook, "Bash"):
            await gate.decide(_pre_tool_use(name, {}))
        return [data["name"] for _phase, data in owner.calls]

    run_turn = policy_hook.wrap_run_turn(lambda *_args: None)
    run_turn(owner, [], tools, "")
    shell = "PowerShell" if IS_WINDOWS else "Bash"
    assert await judged_by_the_hook() == [*only_by_the_hook, shell]
    # A later turn without the server's tools leaves nothing to it.
    run_turn(owner, [], [], "")
    assert {"echo__say", "load_skill"} <= set(await judged_by_the_hook())


def test_a_users_mcp_server_named_omnigent_is_evaluated() -> None:
    owner = _Owner("POLICY_ACTION_DENY", "blocked")
    name = "mcp__omnigent__sys_session_create"

    output = asyncio.run(CodexPolicyGate(owner).decide(_pre_tool_use(name, {})))

    assert _decision(output) == ("deny", "blocked")
    assert [data["name"] for _phase, data in owner.calls] == [name]


def test_a_failed_evaluation_denies() -> None:
    class _Failing(_Owner):
        async def _policy_evaluator(self, phase: str, data: dict[str, object]) -> SimpleNamespace:
            raise RuntimeError("server down")

    output = asyncio.run(CodexPolicyGate(_Failing("x")).decide(_pre_tool_use("Bash", {})))

    assert _decision(output) is not None and _decision(output)[0] == "deny"  # type: ignore[index]


def test_the_hook_reaches_the_gate_over_loopback_and_needs_its_token(tmp_path: Path) -> None:
    owner = _Owner("POLICY_ACTION_DENY", "blocked")
    payload = _pre_tool_use("Bash", _FORCE_PUSH)

    async def scenario() -> tuple[object, object]:
        gate = CodexPolicyGate(owner)
        await gate.start()
        try:
            gate.register(tmp_path, _REACHABLE_WORKER)  # type: ignore[arg-type]
            answered = await asyncio.to_thread(ask_gate, tmp_path, payload)
            endpoint = json.loads((tmp_path / ENDPOINT_FILE).read_text(encoding="utf-8"))
            endpoint["token"] = "forged"
            (tmp_path / ENDPOINT_FILE).write_text(json.dumps(endpoint), encoding="utf-8")
            forged = await asyncio.to_thread(ask_gate, tmp_path, payload)
        finally:
            gate.close()
        return answered, forged

    answered, forged = asyncio.run(scenario())

    assert _decision(answered) == ("deny", "blocked")  # type: ignore[arg-type]
    forged_decision = _decision(forged)  # type: ignore[arg-type]
    assert forged_decision is not None and forged_decision[0] == "deny"
    assert "unreachable" in forged_decision[1]
    assert len(owner.calls) == 1


def test_the_hook_denies_when_no_gate_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(_pre_tool_use("Bash", _FORCE_PUSH))))

    assert policy_hook.main(["evaluate-policy", "--bridge-dir", str(tmp_path)]) == 0

    decision = _decision(json.loads(capsys.readouterr().out))
    assert decision is not None and decision[0] == "deny"
    assert "unreachable" in decision[1]


@pytest.mark.parametrize(
    ("session", "relay", "refused"),
    [
        ({}, None, True),
        ({"_disable_native_tools": False}, None, True),
        ({"_disable_native_tools": True}, None, False),
        # ``egress_rules`` and a signer take the network away too, and always did.
        ({}, object(), False),
        ({"_signer_factory": object()}, None, False),
        ({"_signer_factory": None}, None, True),
    ],
    ids=["plain", "own-tools", "no-own-tools", "egress-rules", "signer", "no-signer"],
)
async def test_which_sandbox_without_network_starts(
    tmp_path: Path, session: dict[str, object], relay: object, refused: bool
) -> None:
    """An agent file can ask for this sandbox, and the hook cannot reach the gate from it."""

    async def cli_version(_path: str) -> None:
        return None

    module = SimpleNamespace(
        _codex_binary_identity=lambda _path: None, _codex_cli_version=cli_version
    )
    codex = SimpleNamespace(_codex_path="codex", **session)
    attach_policy_owner(codex, _Owner("POLICY_ACTION_DENY"))
    gate = await policy_hook._gate_for(module, codex)
    assert gate is not None
    isolated = CodexWorkerLaunch(
        launch_path="codex",
        sandboxed=True,
        allow_network=False,
        _egress_handle=relay,  # type: ignore[arg-type]
    )
    try:
        with (
            pytest.raises(RuntimeError, match="sandbox without network")
            if refused
            else contextlib.nullcontext()
        ):
            gate.register(tmp_path, isolated)
    finally:
        gate.close()
    assert not gate.registered
    assert not (tmp_path / "hooks.json").exists()


def _hooks_list(cwd: str, status: str | None) -> dict[str, object]:
    hooks = (
        []
        if status is None
        else [
            {
                "key": "k1",
                "command": f"py -I -m {HOOK_MODULE} evaluate-policy",
                "currentHash": "h1",
                "sourcePath": "home/hooks.json",
                "displayOrder": 0,
                "trustStatus": status,
            }
        ]
    )
    errors = [] if hooks else [{"path": cwd, "message": "config.toml:2:4: key with no value"}]
    return {"result": {"data": [{"cwd": cwd, "hooks": hooks, "errors": errors}]}}


@pytest.mark.parametrize(
    ("said", "shown"),
    [
        (
            ": TOML parse error at line 1, column 22\n  |\n"
            '1 | MY_PAT = "s3cret\r\n  |                 ^\n'
            'invalid basic string, expected `"`\n',
            ': TOML parse error at line 1, column 22: invalid basic string, expected `"`',
        ),
        (
            ": TOML parse error at line 12, column 26\n   |\n"
            '12 | env = { DB = "s3cret" \r\n   |                      ^\n'
            "unclosed inline table, expected `}`\n",
            ": TOML parse error at line 12, column 26: unclosed inline table, expected `}`",
        ),
        (
            ':3:8: invalid type: string "--k \\"s3cret\\", expected s3cret", expected a sequence',
            ":3:8: invalid type: string, expected a sequence",
        ),
        (
            ":3:14: invalid type: integer `5343237`, expected a string",
            ":3:14: invalid type: integer, expected a string",
        ),
        (
            ":2:11: invalid type: floating point `53.43237`, expected a string",
            ":2:11: invalid type: floating point, expected a string",
        ),
        (
            ":1:16: unknown variant `s3cret-`x` y`, expected one of `read-only`, `full`",
            ":1:16: unknown variant, expected one of `read-only`, `full`",
        ),
        (
            ":1:16: unknown variant `s3cret\ns3cret`, expected one of `read-only`, `full`",
            ":1:16: unknown variant, expected one of `read-only`, `full`",
        ),
        (
            ":2:11: invalid type: sequence, expected a string",
            ":2:11: invalid type: sequence, expected a string",
        ),
    ],
    ids=["string", "table", "arguments", "number", "fraction", "variant", "two lines", "no value"],
)
def test_a_broken_configuration_is_named_without_its_values(
    said: str, shown: str, tmp_path: Path
) -> None:
    """The messages are those of Codex 0.180; any value of the file can be a secret."""
    errors = [{"path": "x", "message": f"Error parsing config.toml{said}"}]

    listed = {"result": {"data": [{"errors": errors}, {"errors": errors}]}}
    reason = codex_config_errors(listed, tmp_path, tmp_path)

    assert reason == f"Error parsing config.toml{shown}"


@pytest.mark.parametrize(
    ("method", "said", "shown"),
    [
        (
            "thread/start",
            "failed to load configuration: config.toml: TOML parse error at line 1, column 22\n"
            '  |\n1 | MY_PAT = "s3cret\r\n  |                 ^\ninvalid basic string\n',
            "failed to load configuration: config.toml: TOML parse error at line 1, column 22: "
            "invalid basic string",
        ),
        (
            "thread/start",
            'failed to load configuration: config.toml:3:8: invalid type: string "s3cret", '
            "expected a sequence",
            "failed to load configuration: config.toml:3:8: invalid type: string, "
            "expected a sequence",
        ),
        (
            "thread/start",
            "failed to load configuration: The file is not there. (os error 2)",
            "Codex was not started, because it cannot read its configuration. Correct this, then "
            f"start the session again: model_catalog_json names a missing file: {{home}}{os.sep}"
            "gone.json",
        ),
        ("turn/start", "thread not found:\n  | x\n", "thread not found:\n  | x\n"),
    ],
    ids=["line", "value", "missing file", "another request"],
)
async def test_a_refused_thread_names_a_broken_configuration_without_its_values(
    method: str, said: str, shown: str, tmp_path: Path
) -> None:
    """A session without network has no check that would read the configuration first."""
    session = object.__new__(_CodexAppServerSession)
    session._transport_error = None
    session._next_id = 1
    session._pending_requests = {}
    session._codex_home_dir = tmp_path
    session._cwd = str(tmp_path)
    (tmp_path / "config.toml").write_text('model_catalog_json = "gone.json"\n')
    shown = shown.replace("{home}", str(tmp_path))
    refusal = {"code": -32600, "message": said}

    async def answer(message: dict[str, object]) -> None:
        session._pending_requests[message["id"]].set_result({"error": refusal})

    session._send_message = answer

    with pytest.raises(RuntimeError) as refused:
        await session._request(method, {})

    assert str(refused.value) == str({"code": -32600, "message": shown})
    # A logged traceback shows the causes as well.
    assert "s3cret" not in "".join(traceback.format_exception(refused.value))


async def test_a_lost_codex_keeps_its_own_error_when_a_thread_starts() -> None:
    session = object.__new__(_CodexAppServerSession)
    session._transport_error = lost = RuntimeError("Codex closed")

    with pytest.raises(RuntimeError) as refused:
        await session._request("thread/start", {})

    assert refused.value is lost


@pytest.mark.parametrize(
    ("statuses", "error"),
    [
        (["untrusted", "trusted"], None),
        (["untrusted", "untrusted"], "still untrusted"),
        ([None], "config.toml:2:4: key with no value"),
    ],
)
def test_the_policy_hook_must_end_up_trusted(
    statuses: list[str | None],
    error: str | None,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    listings = iter(statuses)
    writes: list[object] = []

    async def request(method: str, params: dict[str, object]) -> dict[str, object]:
        if method == "hooks/list":
            return _hooks_list("/work", next(listings))
        writes.append(params)
        return {}

    if error is None:
        asyncio.run(trust_policy_hooks(request, home=tmp_path, cwd="/work"))
        assert writes and "k1" in json.dumps(writes[0])
    else:
        # The person can only correct what the message names.
        named = error.startswith("config.toml")
        said = "cannot read its configuration" if named else "could not check its tool calls"
        with pytest.raises(RuntimeError, match=said) as refused:
            asyncio.run(trust_policy_hooks(request, home=tmp_path, cwd="/work"))
        assert error in caplog.text
        assert (error in str(refused.value)) == named


@pytest.mark.parametrize(
    ("file_exists", "said", "named"),
    [
        (False, "Error: Model provider `own` not found", True),
        (True, "Error: Model provider `own` not found", False),
        (False, "Error: another reason", False),
    ],
)
@pytest.mark.parametrize(
    "owner", [None, _Owner("POLICY_ACTION_ALLOW", "")], ids=["unchecked", "checked"]
)
async def test_a_codex_that_ends_over_a_missing_file_names_it(
    owner: _Owner | None, file_exists: bool, said: str, named: bool, tmp_path: Path
) -> None:
    """Codex drops the launch's provider with the configuration, and ends without its reason."""
    catalog = tmp_path / "catalog.json"
    (tmp_path / "config.toml").write_text('model_catalog_json = "catalog.json"')
    if file_exists:
        catalog.touch()
    ended = HarnessTransportClosedError("Codex app-server closed stdout")
    session = SimpleNamespace(
        _started=False,
        _codex_path="codex",
        _cwd=str(tmp_path),
        _home_env_var="CODEX_HOME",
        _home_dir_name=".codex",
        _recent_stderr=[said],
    )
    policy_hook.attach_policy_owner(session, owner)
    module = SimpleNamespace(
        _codex_binary_identity=lambda _path: None,
        _codex_cli_version=AsyncMock(return_value=None),
        _codex_home_config_source_from_env=lambda *_names: tmp_path,
    )

    with pytest.raises(RuntimeError) as refused:
        await policy_hook.wrap_start_unchecked(module, AsyncMock(side_effect=ended))(session)

    if named:
        assert str(refused.value).endswith(f"model_catalog_json names a missing file: {catalog}")
        assert "cannot read its configuration" in str(refused.value)
    else:
        assert refused.value is ended


def test_the_gate_serves_until_the_codex_reader_stops(tmp_path: Path) -> None:
    owner = _Owner("POLICY_ACTION_DENY", "blocked")
    payload = _pre_tool_use("Bash", _FORCE_PUSH)

    async def version(_path: str) -> tuple[int, int, int]:
        return (0, 150, 0)

    executor_module = SimpleNamespace(
        _codex_binary_identity=lambda _path: None, _codex_cli_version=version
    )
    trusted = _hooks_list(str(tmp_path), "trusted")

    async def scenario() -> tuple[object, object, list[str]]:
        methods: list[str] = []

        async def request(method: str, params: dict[str, object]) -> dict[str, object]:
            methods.append(method)
            return trusted

        reader = asyncio.get_running_loop().create_future()
        session = SimpleNamespace(
            _started=False,
            _codex_path="codex",
            _cwd=str(tmp_path),
            _codex_home_dir=tmp_path,
            _request=request,
            _reader_task=None,
            _events=asyncio.Queue(),
        )
        attach_policy_owner(session, owner)

        async def start(self: SimpleNamespace) -> None:
            prepare = policy_hook.wrap_prepare_codex_worker(lambda **_kw: _REACHABLE_WORKER)
            prepare(codex_home=str(tmp_path))
            self._started, self._reader_task = True, reader

        await policy_hook.wrap_start_unchecked(executor_module, start)(session)
        while_running = await asyncio.to_thread(ask_gate, tmp_path, payload)
        reader.set_result(None)
        await asyncio.sleep(0)
        after_exit = await asyncio.to_thread(ask_gate, tmp_path, payload)
        return while_running, after_exit, methods

    while_running, after_exit, methods = asyncio.run(scenario())

    assert methods == ["hooks/list"]
    assert _decision(while_running) == ("deny", "blocked")  # type: ignore[arg-type]
    assert "unreachable" in _decision(after_exit)[1]  # type: ignore[arg-type, index]


@pytest.mark.parametrize(
    ("allowed", "changed", "ended"),
    [
        (False, {}, True),
        (True, {}, False),
        (False, {"status": "blocked"}, False),
        # Codex numbers the hooks of all files; this one is the person's own.
        (False, {"displayOrder": 1}, False),
        (False, {"sourcePath": "other/hooks.json"}, False),
    ],
    ids=["unanswered", "allowed", "denied", "another hook of the file", "another file"],
)
async def test_codex_is_ended_when_its_check_ended_without_an_answer(
    tmp_path: Path, allowed: bool, changed: dict[str, object], ended: bool
) -> None:
    """On Windows, Codex runs a call whose hook was ended, whatever the exit code was."""
    killed: list[object] = []

    async def version(_path: str) -> tuple[int, int, int]:
        return (0, 180, 0)

    executor_module = SimpleNamespace(
        _codex_binary_identity=lambda _path: None,
        _codex_cli_version=version,
        _kill_process_tree=killed.append,
    )
    reader = asyncio.get_running_loop().create_future()
    session = _CodexAppServerSession(
        codex_path="codex", cwd=str(tmp_path), env={}, tool_executor=None
    )
    session._request = AsyncMock(return_value=_hooks_list(str(tmp_path), "trusted"))
    attach_policy_owner(
        session, _Owner("POLICY_ACTION_ALLOW" if allowed else "POLICY_ACTION_DENY")
    )

    async def start(self: _CodexAppServerSession) -> None:
        prepare = policy_hook.wrap_prepare_codex_worker(lambda **_kw: _REACHABLE_WORKER)
        prepare(codex_home=str(tmp_path))
        self._started, self._reader_task = True, reader
        self._proc = SimpleNamespace(pid=1)

    run = {
        "eventName": "preToolUse",
        "sourcePath": "home/hooks.json",
        "displayOrder": 0,
        "status": "completed",
        **changed,
    }
    run["id"] = f"pre-tool-use:{run['displayOrder']}:{run['sourcePath']}:call_1"
    report = {"method": "hook/completed", "params": {"threadId": "t", "turnId": "u", "run": run}}

    await policy_hook.wrap_start_unchecked(executor_module, start)(session)
    try:
        payload = {**_pre_tool_use("Bash", {"command": "ls"}), "tool_use_id": "call_1"}
        await asyncio.to_thread(ask_gate, tmp_path, payload)
        await session._events.put(report)
    finally:
        reader.set_result(None)

    said = session._events.get_nowait()
    if not ended:
        assert (said, killed) == (report, [])
        return
    assert killed == [session._proc]
    assert "Send your message again" in str(said)
    # The turn is not repeated by itself, and the next message starts another Codex.
    assert not said.replay_safe
    assert session._transport_error is said


def test_a_call_without_a_report_of_our_hook_is_logged_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Codex can number the hook differently than its list; nothing would end Codex then."""
    let_run = policy_hook.LetRun()

    def finished(call: str, number: int) -> None:
        path = "home/hooks.json"
        run = {"eventName": "preToolUse", "sourcePath": path, "status": "completed"}
        run["id"] = f"pre-tool-use:{number}:{path}:{call}"
        reports = (
            {"method": "hook/completed", "params": {"run": {**run, "displayOrder": number}}},
            {"method": "item/completed", "params": {"item": {"id": call}}},
        )
        let_run.add(call)
        for report in reports:
            assert not let_run.ended_unanswered(report, lambda run: run["displayOrder"] == 0)

    finished("call_1", 0)
    assert "reported no end of the policy hook" not in caplog.text
    finished("call_2", 1)
    finished("call_3", 1)
    assert caplog.text.count("reported no end of the policy hook for a tool call (call_2)") == 1
    assert "call_3" not in caplog.text


@pytest.mark.parametrize(
    ("version", "refused"), [((0, 128, 9), True), ((0, 129, 0), False), (None, False)]
)
def test_a_codex_that_cannot_trust_hooks_refuses_the_session(
    version: tuple[int, int, int] | None, refused: bool
) -> None:
    async def cli_version(_path: str) -> tuple[int, int, int] | None:
        return version

    executor_module = SimpleNamespace(
        _codex_binary_identity=lambda _path: None, _codex_cli_version=cli_version
    )
    session = SimpleNamespace(_codex_path="codex")
    attach_policy_owner(session, _Owner("POLICY_ACTION_ALLOW"))

    if refused:
        with pytest.raises(RuntimeError, match="is too old for policies"):
            asyncio.run(policy_hook._gate_for(executor_module, session))
        return
    gate = asyncio.run(policy_hook._gate_for(executor_module, session))
    assert gate is not None
    gate.close()
