"""Windows variants of the Pi gateway helper tests that run POSIX shell helpers."""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import shutil
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from omnigent.inner._proc import process_alive
from omnigent.inner.databricks_executor import DatabricksCredentials
from omnigent.inner.executor import ExecutorError
from omnigent.inner.pi_executor import PiExecutor, _build_models_json, _PiRpcSession
from omnigent.native.shell import shell_join
from tests.inner.test_pi_executor import _FakeProcess, _jwt_expiring_in, _run


def test_gateway_seeds_managed_settings_from_global_agent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gateway mode copies global Pi settings into the managed agent dir."""
    global_agent = tmp_path / "pi-agent"
    global_agent.mkdir()
    (global_agent / "settings.json").write_text(
        json.dumps({"extensions": ["/ext/demo.ts"], "packages": ["npm:@x/y"]}),
        encoding="utf-8",
    )
    (global_agent / "npm").mkdir()
    probe = tmp_path / "symlink-probe"
    try:
        probe.symlink_to(global_agent / "npm", target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink privilege is required for Pi resource linking")
        raise
    probe.unlink()
    (global_agent / "mcp.json").write_text('{"mcpServers": {"custom": {}}}', encoding="utf-8")
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(global_agent))
    monkeypatch.setattr(
        "omnigent.inner.pi_settings.DEFAULT_PI_AGENT_DIR",
        global_agent,
    )
    with (
        patch("omnigent.inner.pi_executor._find_pi_cli", return_value="/usr/bin/pi"),
        patch(
            "omnigent.inner.pi_executor._read_databrickscfg",
            return_value=DatabricksCredentials(host="https://h.example.com", token="tok"),
        ),
    ):
        executor = PiExecutor(gateway=True)
        _run(executor._get_gateway_token())

    # Use the actual spawn environment, not a later change to the parent process.
    executor._env["PI_CODING_AGENT_DIR"] = "pi-agent"
    executor._cwd = str(tmp_path)
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "wrong-root"))
    config = executor._build_env_and_dir(
        [], 12345, "bridge-token", _build_models_json("https://h.example.com", "tok")
    )
    try:
        managed_dir = Path(config.env["PI_CODING_AGENT_DIR"])
        settings = json.loads((managed_dir / "settings.json").read_text(encoding="utf-8"))
        assert settings["extensions"] == [
            "/ext/demo.ts" if os.name == "posix" else str(global_agent / "/ext/demo.ts")
        ]
        assert settings["packages"] == ["npm:@x/y"]
        assert (managed_dir / "npm").is_symlink()
        assert (managed_dir / "mcp.json").resolve() == (global_agent / "mcp.json").resolve()
    finally:
        shutil.rmtree(config.tmp_dir, ignore_errors=True)


@pytest.mark.parametrize("credential_source", ["command", "profile"])
async def test_gateway_refresh_reuses_process_and_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, credential_source: str
) -> None:
    from omnigent.inner import pi_executor

    if not shutil.which("node"):
        pytest.skip("node is required for the generated credential client")
    private_dir = tmp_path / "Pi's config"
    private_dir.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr("omnigent.inner.pi_settings.DEFAULT_PI_AGENT_DIR", tmp_path / "pi-agent")
    monkeypatch.setattr(tempfile, "tempdir", str(private_dir))
    current_token = "initial-token"

    async def fetch_token(_, **_kwargs):
        return current_token

    monkeypatch.setattr(pi_executor, "_fetch_shell_command_token", fetch_token)
    monkeypatch.setattr(
        pi_executor,
        "_read_databrickscfg",
        lambda _: (
            DatabricksCredentials(host="https://example.test", token=current_token)
            if current_token
            else None
        ),
    )

    async def start(rpc, *args, **kwargs):
        rpc.process = _FakeProcess()

    monkeypatch.setattr(_PiRpcSession, "start", start)
    executor = PiExecutor(
        pi_path="/usr/bin/pi",
        gateway=True,
        model="mock-model",
        gateway_host="https://example.test" if credential_source == "command" else None,
        gateway_auth_command="get-token" if credential_source == "command" else None,
        gateway_auth_refresh_interval_ms="0",
    )
    monkeypatch.setattr(executor, "_load_gateway_model_wire_apis", AsyncMock(return_value={}))
    try:
        events = [e async for e in executor.run_turn([], [], "")]
        assert not [e for e in events if isinstance(e, ExecutorError)]
        rpc = executor._session_states["__default__"].rpc
        agent_dir = Path(rpc._tmp_dir)
        if os.name != "nt":
            assert agent_dir.stat().st_mode & 0o777 == 0o700
            assert (agent_dir / "gateway-auth.cjs").stat().st_mode & 0o777 == 0o600
            assert (agent_dir / "gateway-auth.json").stat().st_mode & 0o777 == 0o600
        models_text = (agent_dir / "models.json").read_text()
        bridge_token = executor._tool_server.token
        assert bridge_token not in models_text
        assert bridge_token not in (agent_dir / "gateway-auth.cjs").read_text()
        command = next(iter(json.loads(models_text)["providers"].values()))["apiKey"][1:]
        for current_token in (
            "initial-token",
            "!literal-$TOKEN-$(no-execution)",
            None,
            "recovered-token",
        ):
            # Run the actual JS client asynchronously so the parent can serve it.
            process = await asyncio.create_subprocess_shell(
                command, stdout=asyncio.subprocess.PIPE
            )
            stdout, _ = await asyncio.wait_for(process.communicate(), 10)
            assert bool(process.returncode == 0) is bool(current_token)
            assert stdout.decode() == (current_token or "")
            events = [e async for e in executor.run_turn([], [], "")]
            assert bool([e for e in events if isinstance(e, ExecutorError)]) is (
                current_token is None
            )
            assert executor._session_states["__default__"].rpc is rpc
            if current_token:
                assert current_token not in models_text
    finally:
        server = executor._tool_server
        await executor.close()
    assert not agent_dir.exists()
    assert not server._clients


@pytest.mark.parametrize(
    ("script", "error"),
    [
        (
            "import sys; print('secret'); print('secret', file=sys.stderr); sys.exit(1)",
            "command failed",
        ),
        ("print('  ')", "empty token"),
        ("import time; time.sleep(30)", "timed out"),
    ],
)
async def test_gateway_helper_failure_is_bounded_and_redacted(monkeypatch, script, error):
    from omnigent.inner import pi_executor

    if error == "timed out":
        monkeypatch.setattr(pi_executor, "_GATEWAY_AUTH_TIMEOUT_S", 0.05)
    command = shell_join([sys.executable, "-c", script])
    with pytest.raises(OSError, match=error) as failure:
        await pi_executor._fetch_shell_command_token(command)
    assert "secret" not in str(failure.value)


def _helper_command(posix_command: str, script: str, *args: object) -> str:
    """The POSIX helper, or on Windows (cmd) an equivalent one-line Python helper."""
    if os.name == "posix":
        return posix_command
    return shell_join([sys.executable, "-c", script, *map(str, args)])


async def test_gateway_refresh_before_turn_outlasts_the_bridge_deadline(monkeypatch):
    # A helper slower than Pi's bridge budget (a host busy starting other agents)
    # must not fail the turn: the refresh before Pi starts has no Pi deadline.
    from omnigent.inner import pi_executor

    monkeypatch.setattr(pi_executor, "_GATEWAY_AUTH_TIMEOUT_S", 0.1)
    monkeypatch.setattr(pi_executor, "_GATEWAY_BRIDGE_TIMEOUT_S", 0.2)
    monkeypatch.setattr(pi_executor, "_GATEWAY_TURN_AUTH_TIMEOUT_S", 5)
    executor = PiExecutor(
        pi_path="/usr/bin/pi",
        gateway=True,
        gateway_host="https://example.test",
        gateway_auth_command=_helper_command(
            "sleep 0.5; printf slow-token",
            "import sys,time; time.sleep(0.5); sys.stdout.write('slow-token')",
        ),
        gateway_auth_refresh_interval_ms="0",
    )
    with pytest.raises(OSError, match="timed out"):
        await executor._get_gateway_token()
    assert await executor._get_gateway_token(before_turn=True) == "slow-token"


@pytest.mark.parametrize(("old_lifetime_s", "reused"), [(600, True), (10, False), (None, False)])
async def test_gateway_slow_refresh_reuses_only_an_unexpired_token(
    tmp_path, monkeypatch, old_lifetime_s, reused
):
    # A workspace too slow to renew the token within Pi's command deadline must not fail
    # the request while the cached token's exp claim leaves it valid.
    from omnigent.inner import pi_executor

    monkeypatch.setattr(pi_executor, "_GATEWAY_AUTH_TIMEOUT_S", 0.2)
    monkeypatch.setattr(pi_executor, "_GATEWAY_TURN_AUTH_TIMEOUT_S", 5)
    old = "opaque-token" if old_lifetime_s is None else _jwt_expiring_in(old_lifetime_s)
    new = _jwt_expiring_in(3600)
    token_file, delay_file, runs_file = tmp_path / "token", tmp_path / "delay", tmp_path / "runs"
    token_file.write_text(old)
    delay_file.write_text("0")
    files = {
        name: shlex.quote(str(path))
        for name, path in [("token", token_file), ("delay", delay_file), ("runs", runs_file)]
    }
    executor = PiExecutor(
        pi_path="/usr/bin/pi",
        gateway=True,
        gateway_host="https://example.test",
        gateway_auth_command=_helper_command(
            f"echo run >> {files['runs']}; sleep $(cat {files['delay']}); cat {files['token']}",
            "import sys,time; open(sys.argv[3],'a').write('run '); "
            "time.sleep(float(open(sys.argv[2]).read())); "
            "sys.stdout.write(open(sys.argv[1]).read())",
            token_file,
            delay_file,
            runs_file,
        ),
        gateway_auth_refresh_interval_ms="0",
    )
    try:
        assert await executor._get_gateway_token(before_turn=True) == old
        token_file.write_text(new)
        delay_file.write_text("1")
        if reused:
            assert await executor._get_gateway_token() == old
        else:
            with pytest.raises(OSError, match="timed out"):
                await executor._get_gateway_token()
        # The slow helper was not killed: its token answers the next request.
        assert await executor._get_gateway_token(before_turn=True) == new
        assert runs_file.read_text().count("run") == 2
    finally:
        await executor.close()


async def test_gateway_slow_refresh_rechecks_expiry_after_the_host_sleeps(tmp_path, monkeypatch):
    # The monotonic clock stops while a host sleeps, so only the token's exp claim, read
    # against wall time, can tell that the cached token expired in the meantime.
    from omnigent.inner import pi_executor

    monkeypatch.setattr(pi_executor, "_GATEWAY_AUTH_TIMEOUT_S", 0.2)
    monkeypatch.setattr(pi_executor, "_GATEWAY_TURN_AUTH_TIMEOUT_S", 5)
    token = _jwt_expiring_in(600)
    delay_file = tmp_path / "delay"
    delay_file.write_text("0")
    executor = PiExecutor(
        pi_path="/usr/bin/pi",
        gateway=True,
        gateway_host="https://example.test",
        gateway_auth_command=_helper_command(
            f"sleep $(cat {shlex.quote(str(delay_file))}); printf %s {token}",
            "import sys,time; time.sleep(float(open(sys.argv[1]).read())); "
            "sys.stdout.write(sys.argv[2])",
            delay_file,
            token,
        ),
        gateway_auth_refresh_interval_ms="0",
    )
    try:
        assert await executor._get_gateway_token(before_turn=True) == token
        delay_file.write_text("1")
        monkeypatch.setattr(
            pi_executor,
            "time",
            SimpleNamespace(monotonic=time.monotonic, time=lambda: time.time() + 1000),
        )
        with pytest.raises(OSError, match="timed out"):
            await executor._get_gateway_token()
    finally:
        await executor.close()


@pytest.mark.parametrize(
    ("broken_helper", "cached", "outcome"),
    [
        ("exit 1", "jwt", "command failed"),
        ("sleep 30", "jwt", None),
        ("sleep 30", "opaque", "timed out"),
    ],
    ids=["failing-helper", "hung-helper", "hung-helper-opaque-token"],
)
async def test_gateway_refresh_falls_back_only_for_a_slow_helper(
    tmp_path, monkeypatch, broken_helper, cached, outcome
):
    # A helper that exits with an error (signed out, revoked) fails the request even while
    # the cached token has plenty of lifetime left. One that outlives its own budget only
    # ran slow, so an unexpired token still covers it, on both waiting paths.
    from omnigent.inner import pi_executor

    # The helper's budget ends before the bridge stops waiting, so both paths see it lapse.
    # Windows needs headroom for the first (healthy) helper's cmd + Python startup.
    turn_budget_s = 0.3 if os.name == "posix" else 2
    monkeypatch.setattr(pi_executor, "_GATEWAY_TURN_AUTH_TIMEOUT_S", turn_budget_s)
    monkeypatch.setattr(pi_executor, "_GATEWAY_AUTH_TIMEOUT_S", 5)
    token = _jwt_expiring_in(600) if cached == "jwt" else "opaque-token"
    broken_flag = tmp_path / "broken"
    executor = PiExecutor(
        pi_path="/usr/bin/pi",
        gateway=True,
        gateway_host="https://example.test",
        gateway_auth_command=_helper_command(
            f"if [ -e {shlex.quote(str(broken_flag))} ]; then {broken_helper}; fi; "
            f"printf %s {token}",
            "import os,sys,time; "
            "os.path.exists(sys.argv[1]) and "
            "(sys.exit(1) if sys.argv[2] == 'fail' else time.sleep(30)); "
            "sys.stdout.write(sys.argv[3])",
            broken_flag,
            "fail" if broken_helper == "exit 1" else "hang",
            token,
        ),
        gateway_auth_refresh_interval_ms="0",
    )
    try:
        assert await executor._get_gateway_token(before_turn=True) == token
        broken_flag.touch()
        for before_turn in (False, True):
            if outcome is None:
                assert await executor._get_gateway_token(before_turn=before_turn) == token
            else:
                with pytest.raises(OSError, match=outcome):
                    await executor._get_gateway_token(before_turn=before_turn)
    finally:
        await executor.close()


async def test_gateway_close_reaps_a_refresh_no_request_awaits(tmp_path, monkeypatch):
    # Once a request reuses the old token, the slow helper runs on with nothing waiting
    # for it; closing the executor must still kill it.
    from omnigent.inner import pi_executor

    monkeypatch.setattr(pi_executor, "_GATEWAY_AUTH_TIMEOUT_S", 0.2)
    token = _jwt_expiring_in(600)
    marker, pid_file = (shlex.quote(str(tmp_path / name)) for name in ("ran", "helper pid"))
    executor = PiExecutor(
        pi_path="/usr/bin/pi",
        gateway=True,
        gateway_host="https://example.test",
        gateway_auth_command=_helper_command(
            f"if [ -e {marker} ]; then echo $$ > {pid_file}; sleep 30 & wait; fi; "
            f"touch {marker}; printf %s {token}",
            "import os,sys,time; second = os.path.exists(sys.argv[1]); "
            "open(sys.argv[1],'a').close(); "
            "second and (open(sys.argv[2]+'.tmp','w').write(str(os.getpid())), "
            "os.replace(sys.argv[2]+'.tmp',sys.argv[2]), time.sleep(30)); "
            "sys.stdout.write(sys.argv[3])",
            tmp_path / "ran",
            tmp_path / "helper pid",
            token,
        ),
        gateway_auth_refresh_interval_ms="0",
    )
    try:
        assert await executor._get_gateway_token(before_turn=True) == token
        assert await executor._get_gateway_token() == token
        async with asyncio.timeout(3):
            while not (tmp_path / "helper pid").exists():
                await asyncio.sleep(0.01)
        pid = int((tmp_path / "helper pid").read_text())
    finally:
        await asyncio.wait_for(executor.close(), 3)
    if os.name == "posix":
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    else:
        # TerminateProcess is asynchronous; allow it to land (the helper sleeps 30s).
        deadline = time.monotonic() + 5
        while process_alive(pid) and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert not process_alive(pid)


async def test_gateway_bridge_authenticates_and_cancels_helper_on_shutdown(tmp_path):
    pid_file = tmp_path / "helper pid"
    helper = tmp_path / "gateway helper.py"
    helper.write_text(
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "destination = Path(sys.argv[1])\n"
        "pending = destination.with_suffix('.tmp')\n"
        "pending.write_text(str(os.getpid()), encoding='utf-8')\n"
        "pending.replace(destination)\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    executor = PiExecutor(
        pi_path="/usr/bin/pi",
        gateway=True,
        gateway_host="https://example.test",
        gateway_auth_command=shell_join([sys.executable, str(helper), str(pid_file)]),
    )
    assert not pid_file.exists(), "construction must not run a blocking auth helper"
    port = await executor._ensure_tool_server([])
    server = executor._tool_server
    try:
        for token in (None, server.token + "wrong"):
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(json.dumps({"kind": "gateway_auth", "token": token}).encode() + b"\n")
            await writer.drain()
            assert json.loads(await reader.readline())["error"] == "unauthorized"
            writer.close()
            await writer.wait_closed()
        assert not pid_file.exists(), "unauthenticated requests must not resolve credentials"
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(json.dumps({"kind": "gateway_auth", "token": server.token}).encode() + b"\n")
        await writer.drain()
        async with asyncio.timeout(3):
            while not pid_file.exists():
                await asyncio.sleep(0.01)
        pid = int(pid_file.read_text())
    finally:
        await asyncio.wait_for(executor.close(), 3)
    assert await reader.read() == b""
    writer.close()
    await writer.wait_closed()
    assert not server._clients
    assert not process_alive(pid)
