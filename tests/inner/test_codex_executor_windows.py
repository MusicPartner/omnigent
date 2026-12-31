"""Windows variants of Codex executor tests that assert POSIX modes, symlinks or HOME."""

from __future__ import annotations

import asyncio
import errno
import json
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from omnigent.inner.codex_executor import _CodexAppServerSession
from omnigent.inner.datamodel import OSEnvSandboxSpec, OSEnvSpec
from tests.inner.test_codex_executor import (
    _CERTIFICATE_STDERR_LINE,
    _FakePipe,
    _FakeProcess,
    _run,
    _ScriptedStdoutPipe,
)


def _codex_symlinks_available(tmp_path: Path) -> bool:
    source = tmp_path / "symlink-probe-source"
    source.write_text("probe")
    try:
        (tmp_path / "symlink-probe-link").symlink_to(source)
    except OSError as exc:
        if sys.platform == "win32" and exc.winerror == 1314:
            return False
        raise
    return True


def test_populate_codex_home_config_copies_remote_mcp_oauth_across_filesystems(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where the store cannot be hard-linked, it is bridged as a private copy."""
    from omnigent.inner.codex_executor import _populate_codex_home_config

    def _cross_device_link(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(os, "link", _cross_device_link)
    source = tmp_path / "real_codex_home"
    source.mkdir()
    (source / ".credentials.json").write_text('{"linear|abc": {"access_token": "t"}}')
    (source / ".credentials.json").chmod(0o600)
    target = tmp_path / "temp_codex_home"
    target.mkdir()

    _populate_codex_home_config(target, source)

    bridged = target / ".credentials.json"
    assert not bridged.is_symlink()
    assert not bridged.samefile(source / ".credentials.json")
    assert bridged.read_text() == '{"linear|abc": {"access_token": "t"}}'
    if os.name != "nt":
        assert stat.S_IMODE(bridged.stat().st_mode) == 0o600
    bridged.write_text('{"linear|abc": {"access_token": "t2"}}')
    assert (source / ".credentials.json").read_text() == '{"linear|abc": {"access_token": "t"}}'


def test_app_server_start_uses_real_home_for_private_inherited_codex_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Empty inherited ``CODEX_HOME`` does not hide the real user login at startup.

    Omnigent itself can be launched from a Codex-managed environment
    where ``CODEX_HOME`` points at an isolated private home. If that
    inherited home lacks Codex auth/config files, app-server startup must
    bridge from the user's real ``~/.codex`` equivalent so Codex sessions
    do not prompt to log in despite the regular CLI already being authenticated.

    :param tmp_path: Temporary directory for isolated Codex homes.
    :param monkeypatch: Pytest fixture used to isolate ``HOME`` and
        inherited ``CODEX_HOME``.
    :returns: None.
    """
    symlinks_available = _codex_symlinks_available(tmp_path)
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    inherited = home / ".omnigent" / "codex-native" / "abc123" / "codex-home"
    inherited.mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(inherited))
    real_codex_home = home / ".codex"
    real_codex_home.mkdir()
    (real_codex_home / "auth.json").write_text('{"auth_mode": "api_key"}')
    (real_codex_home / "config.toml").write_text('model_provider = "openai"')

    async def _t() -> None:
        """
        Drive ``_CodexAppServerSession.start`` with the subprocess boundary stubbed.

        :returns: None.
        """
        fake_proc = _FakeProcess()
        recorded_env: dict[str, str] | None = None
        target_at_spawn: Path | None = None

        async def _fake_create_subprocess_exec(*args, **kwargs):
            """
            Capture the app-server subprocess environment.

            :param args: Positional subprocess argv values.
            :param kwargs: Keyword subprocess options, including ``env``.
            :returns: Fake subprocess handle.
            """
            nonlocal recorded_env, target_at_spawn
            recorded_env = kwargs.get("env")
            assert recorded_env is not None
            target_at_spawn = Path(recorded_env["CODEX_HOME"])
            assert target_at_spawn != inherited
            assert (target_at_spawn / "auth.json").is_symlink() == symlinks_available
            assert not (target_at_spawn / "config.toml").is_symlink()
            assert (target_at_spawn / "config.toml").is_file()
            assert (target_at_spawn / "auth.json").read_text() == '{"auth_mode": "api_key"}'
            assert (target_at_spawn / "config.toml").read_text() == 'model_provider = "openai"'
            return fake_proc

        workspace = tmp_path / "workspace"
        workspace.mkdir()
        session = _CodexAppServerSession(
            codex_path="/bin/echo",
            cwd=str(workspace),
            env={},
            tool_executor=None,
        )
        session._request = AsyncMock(return_value={"result": {}})

        with patch(
            "omnigent.inner.codex_executor._create_subprocess_exec",
            new=_fake_create_subprocess_exec,
        ):
            await session.start()
            assert recorded_env is not None
            assert target_at_spawn is not None
            await session.close()

        assert fake_proc.terminated

    _run(_t())


@pytest.mark.parametrize(
    "private_url,source_defined,selected",
    [
        (None, True, True),
        ("https://private.example.test/v1", True, True),
        (None, False, True),
        (None, True, False),
    ],
    ids=[
        "missing-private-provider",
        "private-provider-wins",
        "missing-source-provider",
        "unselected",
    ],
)
def test_materialize_codex_provider_config_backfills_only_missing_selected_provider(
    tmp_path: Path, private_url: str | None, source_defined: bool, selected: bool
) -> None:
    """Host definitions can fill a missing selection without replacing private choices."""
    import tomllib

    from omnigent.inner.codex_executor import materialize_codex_provider_config

    source = tmp_path / "source"
    source.mkdir()
    original = '[model_providers.unselected]\nname = "Unselected"\n'
    if source_defined:
        original += (
            '[model_providers.gateway]\nname = "Gateway"\n'
            'base_url = "https://source.example.test/v1"\nwire_api = "responses"\n'
        )
    (source / "config.toml").write_text(original)
    private = tmp_path / "private"
    private.mkdir()
    config_path = private / "config.toml"
    private_config = (
        'model = "private-model"\ndeveloper_instructions = "Keep these instructions"\n'
    )
    if private_url is not None:
        private_config += (
            f'[model_providers.gateway]\nname = "Private"\nbase_url = "{private_url}"\n'
        )
    config_path.write_text(private_config)
    overrides = ['model_provider="gateway"'] if selected else []

    assert materialize_codex_provider_config(private, overrides, source_home=source) == overrides

    config = tomllib.loads(config_path.read_text())
    assert config["model"] == "private-model"
    assert config["developer_instructions"] == "Keep these instructions"
    providers = config.get("model_providers", {})
    assert "unselected" not in providers
    if private_url is not None:
        assert providers["gateway"]["base_url"] == private_url
        assert providers["gateway"]["name"] == "Private"
    elif selected and source_defined:
        assert providers["gateway"]["base_url"] == "https://source.example.test/v1"
    else:
        assert "gateway" not in providers
    assert (source / "config.toml").read_text() == original
    if os.name == "posix":
        assert config_path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("source_failure", ["toml", "utf8", "read", "stat"])
def test_materialize_codex_provider_config_skips_unusable_optional_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    source_failure: str,
) -> None:
    """A host source failure cannot preempt providers supplied by other Codex layers."""
    import tomllib

    from omnigent.inner.codex_executor import materialize_codex_provider_config
    from omnigent.spec.types import RetryPolicy

    private = tmp_path / "private"
    private.mkdir()
    config_path = private / "config.toml"
    original_private = (
        'model = "private-model"\n'
        '[model_providers.existing]\nname = "Private"\nbase_url = "https://private.example.test"\n'
    )
    config_path.write_text(original_private)
    source = tmp_path / "source"
    source.mkdir()
    source_path = source / "config.toml"
    original_source = (
        b"model_providers = ["
        if source_failure == "toml"
        else b"\xff"
        if source_failure == "utf8"
        else b""
    )
    source_path.write_bytes(original_source)
    read_text = Path.read_text
    is_file = Path.is_file

    def read(path: Path, encoding: str | None = None, errors: str | None = None) -> str:
        if path == source_path and source_failure == "read":
            raise PermissionError("source read unavailable")
        return read_text(path, encoding=encoding, errors=errors)

    def exists(path: Path) -> bool:
        if path == source_path and source_failure == "stat":
            raise OSError("source metadata unavailable")
        return is_file(path)

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(Path, "is_file", exists)
    overrides = ['model_provider="managed_gateway"']

    assert (
        materialize_codex_provider_config(
            private, overrides, source_home=source, retry_policy=RetryPolicy(max_retries=9)
        )
        == overrides
    )
    assert "skipping unusable Codex source config" in caplog.text
    config = tomllib.loads(config_path.read_text())
    assert config["model"] == "private-model"
    assert set(config["model_providers"]) == {"existing"}
    existing = config["model_providers"]["existing"]
    assert existing["name"] == "Private"
    assert existing["base_url"] == "https://private.example.test"
    assert existing["request_max_retries"] == existing["stream_max_retries"] == 9
    assert source_path.read_bytes() == original_source
    if os.name == "posix":
        assert config_path.stat().st_mode & 0o777 == 0o600


@pytest.fixture
def set_disabled_mcp_server():
    """Mark an MCP server disabled; seeds the state file where ``set_disabled`` is POSIX-only."""
    from omnigent import mcp_disabled_servers as disabled

    def _set(harness: str, server: str) -> None:
        if os.name == "posix":
            disabled.set_disabled(disabled.ServerKey(harness, server), True)
            return
        state_path = disabled.global_config_path().parent / disabled.FILENAME
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(
            json.dumps({"version": 1, "disabled": [{"harness": harness, "server": server}]}),
            encoding="utf-8",
        )

    return _set


@pytest.fixture
def disabled_mcp_session(tmp_path, monkeypatch, request, set_disabled_mcp_server):
    from omnigent import mcp_disabled_servers as disabled
    from tests._helpers.mcp_disabled_servers import isolate_codex_system_layers, launch_activation

    if os.name != "posix":
        # Windows mode bits can't satisfy the POSIX private-home contract.
        request.getfixturevalue("mock_codex_session_home")

    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path / "config"))
    isolate_codex_system_layers(monkeypatch, tmp_path / "etc-codex")
    source_home = tmp_path / "source-codex-home"
    source_home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(source_home))
    set_disabled_mcp_server("codex", "fixture")
    (source_home / "config.toml").write_text('[mcp_servers.fixture]\ncommand="true"\n')
    plans = []
    real_plan = disabled.plan_codex_launch

    def plan(*args, **kwargs):
        result = real_plan(*args, **kwargs)
        plans.append(result)
        return result

    hook = Mock(side_effect=plan)
    monkeypatch.setattr(disabled, "plan_codex_launch", hook)

    async def prepare(_home, overrides, **_kwargs):
        return list(overrides)

    monkeypatch.setattr(
        "omnigent.harnesses.codex_native.app_server.prepare_codex_provider_config", prepare
    )
    session = _CodexAppServerSession(
        codex_path="/bin/echo",
        cwd=str(tmp_path),
        env={},
        tool_executor=None,
        codex_config_overrides=["base=true"],
        active_harnesses=launch_activation(["codex"]),
    )
    spawns = []
    processes = []

    async def spawn(*args, **kwargs):
        spawns.append(args)
        process = _FakeProcess()
        process.stdout = _ScriptedStdoutPipe([])
        processes.append(process)
        return process

    initialize = AsyncMock(return_value={"result": {}})
    monkeypatch.setattr(session, "_request", initialize)
    monkeypatch.setattr("omnigent.inner.codex_executor._create_subprocess_exec", spawn)
    return SimpleNamespace(
        session=session,
        spawns=spawns,
        processes=processes,
        initialize=initialize,
        source_home=source_home,
        hook=hook,
        plans=plans,
    )


@pytest.fixture
def signed_disabled_mcp_session(disabled_mcp_session, monkeypatch):
    from omnigent.inner.codex_worker import CodexWorkerLaunch
    from tests.inner.test_model_signer_lifecycle import _Signer

    harness = disabled_mcp_session
    monkeypatch.setattr("omnigent.inner.codex_executor._populate_codex_home_config", Mock())
    signer = _Signer([])
    harness.signer = signer
    harness.session._signer_factory = lambda: signer
    harness.session._os_env_spec = OSEnvSpec(sandbox=OSEnvSandboxSpec(type="darwin_seatbelt"))
    # Signer homes omit ambient MCPs; this server belongs to the caller's CLI layer.
    harness.baseline = ("base=true", 'mcp_servers.fixture.command="true"')
    harness.session._base_codex_config_overrides = harness.baseline
    monkeypatch.setattr(
        "omnigent.inner.codex_executor.prepare_codex_worker",
        lambda **kwargs: CodexWorkerLaunch("/bin/echo", sandboxed=True),
    )
    return harness


@pytest.mark.parametrize(
    "error",
    [BrokenPipeError(), ConnectionResetError(), None],
    ids=["broken-pipe", "connection-reset", "stdout-eof"],
)
async def test_disabled_mcp_applied_early_exit_relaunches_baseline(
    signed_disabled_mcp_session, caplog, error
):
    from omnigent.mcp_disabled_servers import RELAUNCH_WITHOUT_OVERRIDES_EVENT

    harness = signed_disabled_mcp_session
    session = harness.session

    async def initialize(method, params):
        if len(harness.spawns) == 1:
            session._recent_stderr.append(_CERTIFICATE_STDERR_LINE)
            session._note_stderr_gateway_error(_CERTIFICATE_STDERR_LINE)
            session._saw_connection_retry = True
            process = harness.processes[-1]
            if error is not None:
                process.returncode = 1
                raise error

            async def wait_for_exit():
                # stdout EOF precedes asyncio's child-exit notification.
                await asyncio.sleep(0)
                process.returncode = 1
                return 1

            process.wait = wait_for_exit
            process.stdout = _FakePipe()
            return await _CodexAppServerSession._request(session, method, params)
        assert not harness.signer.closed
        assert session._signer is harness.signer
        assert session._certificate_failure is None
        assert session._recent_stderr == []
        assert not session._saw_connection_retry
        return {"result": {}}

    harness.initialize.side_effect = initialize
    try:
        await harness.session.start()
        baseline_argv = (
            "/bin/echo",
            "app-server",
            "-c",
            harness.baseline[0],
            "-c",
            harness.baseline[1],
            "-c",
            f"sqlite_home={json.dumps(str(session._codex_home_dir))}",
            "-c",
            "features.memories=false",
        )
        assert [args[args.index("/bin/echo") :] for args in harness.spawns] == [
            (*baseline_argv, "-c", "mcp_servers.fixture.enabled=false"),
            baseline_argv,
        ]
        assert not harness.signer.closed
        assert caplog.text.count(RELAUNCH_WITHOUT_OVERRIDES_EVENT) == 1
        harness.hook.assert_called_once()
        assert harness.hook.call_args.kwargs["executor"] == "codex"
        assert harness.hook.call_args.kwargs["active_harnesses"] == ["codex"]
    finally:
        await harness.session.close()
    assert harness.signer.closed
    assert harness.signer.order.count("signer-close") == 1


async def test_disabled_mcp_second_early_exit_is_final(signed_disabled_mcp_session, caplog):
    from omnigent.errors import HarnessTransportClosedError
    from omnigent.mcp_disabled_servers import RELAUNCH_WITHOUT_OVERRIDES_EVENT

    harness = signed_disabled_mcp_session

    async def initialize(*_args, **_kwargs):
        harness.processes[-1].returncode = 1
        raise HarnessTransportClosedError("early EOF", replay_safe=True)

    harness.initialize.side_effect = initialize
    with pytest.raises(HarnessTransportClosedError):
        await harness.session.start()
    assert len(harness.spawns) == 2
    fallback = harness.plans[0].fallback_config_overrides
    assert fallback[:2] == harness.baseline
    assert harness.spawns[1][harness.spawns[1].index("/bin/echo") :] == (
        "/bin/echo",
        "app-server",
        *(arg for override in fallback for arg in ("-c", override)),
    )
    assert caplog.text.count(RELAUNCH_WITHOUT_OVERRIDES_EVENT) == 1
    assert harness.signer.closed
    assert harness.signer.order.count("signer-close") == 1


@pytest.mark.windows_only
def test_a_closed_session_leaves_no_home_with_read_only_files(tmp_path: Path) -> None:
    session = _CodexAppServerSession(codex_path="codex", cwd=None, env={}, tool_executor=None)
    home = tmp_path / "omnigent-codex-home-probe"
    pack = home / ".tmp" / "checkout" / ".git" / "objects" / "pack" / "pack-1.idx"
    pack.parent.mkdir(parents=True)
    pack.write_bytes(b"pack")
    pack.chmod(stat.S_IREAD)
    session._codex_home_dir = home
    session._codex_home_identity = (home.lstat().st_dev, home.lstat().st_ino)

    session._cleanup_process_cwd()

    assert not home.exists()


_WINDOWS_ONLY = pytest.mark.skipif(os.name != "nt", reason="Windows folder rights and file locks")


def _prepare_worker(tmp_path: Path, home: Path, env: dict[str, str]) -> None:
    """Prepare an unsandboxed worker through the executor, with the fork's patches."""
    from omnigent.inner import codex_executor

    codex_executor.prepare_codex_worker(
        codex_path="codex",
        cwd=tmp_path,
        codex_home=home,
        os_env=None,
        spawn_env_names=list(env),
        worker_env=env,
    )


@_WINDOWS_ONLY
def test_a_codex_sdk_session_has_its_own_temp_folder_until_it_closes(tmp_path: Path) -> None:
    session = _CodexAppServerSession(codex_path="codex", cwd=None, env={}, tool_executor=None)
    home = tmp_path / "omnigent-codex-home-probe"
    home.mkdir()
    session._codex_home_dir = home
    session._codex_home_identity = (home.lstat().st_dev, home.lstat().st_ino)
    env = {"TEMP": "shared", "TMP": "shared"}

    _prepare_worker(tmp_path, home, env)

    temp = tmp_path / "omnigent-codex-home-probe-tmp"
    assert env == dict.fromkeys(("TEMP", "TMP", "TMPDIR"), str(temp))
    (temp / "left-by-a-command").write_text("x")
    session._cleanup_process_cwd()
    assert list(tmp_path.iterdir()) == []


def test_a_codex_sdk_session_keeps_the_temp_folder_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.inner import codex_windows

    monkeypatch.setattr(codex_windows, "IS_WINDOWS", False)
    env = {"TEMP": "shared"}

    _prepare_worker(tmp_path, tmp_path / "home", env)

    assert env == {"TEMP": "shared"}
    assert list(tmp_path.iterdir()) == []


@_WINDOWS_ONLY
def test_no_command_can_turn_the_session_temp_folder_into_a_link(tmp_path: Path) -> None:
    from omnigent.inner import codex_windows
    from omnigent.inner.windows_private_path import open_directory
    from tests._helpers.windows_reparse_points import convert_to_junction

    home = tmp_path / "codex-home"
    home.mkdir()
    env: dict[str, str] = {}
    codex_windows.use_session_temp(env, home)
    temp = Path(env["TEMP"])
    try:
        assert temp.parent == home.parent
        # The user by name: Codex's restricted token cannot use "owner rights".
        assert open_directory(temp)
        (held,) = temp.iterdir()
        with pytest.raises(PermissionError):
            held.unlink()
        with pytest.raises(PermissionError):
            held.rename(tmp_path / "moved")
        with pytest.raises(OSError, match="not empty"):
            convert_to_junction(temp, home)

        (temp / "kept").write_text("x")
        codex_windows.use_session_temp(env, home)  # a resume
        assert (temp / "kept").read_text() == "x"
        assert list(temp.glob(".in-use*")) == [held]  # held on, not opened again
    finally:
        codex_windows.release_session_temp(home)


@_WINDOWS_ONLY
@pytest.mark.parametrize("swapped", ["before the check", "after the check"])
def test_a_temp_folder_swapped_while_it_is_opened_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, swapped: str
) -> None:
    from omnigent import windows_reparse
    from omnigent.errors import OmnigentError
    from omnigent.inner import codex_windows
    from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl
    from tests._helpers.windows_reparse_points import convert_to_junction

    home = tmp_path / "codex-home"
    home.mkdir()
    temp = codex_windows.session_temp_folder(home)
    create_directory = _WindowsOwnerAcl.create_directory
    open_beneath = windows_reparse.open_beneath

    def create_then_swap(acl: _WindowsOwnerAcl, path: Path) -> None:
        create_directory(acl, path)
        convert_to_junction(path, home)

    def swap_then_open(directory: int, name: str, access: int, **options: bool) -> int:
        if options.get("create_file"):
            convert_to_junction(temp, home)
        return open_beneath(directory, name, access, **options)

    if swapped == "before the check":
        monkeypatch.setattr(_WindowsOwnerAcl, "create_directory", create_then_swap)
    else:
        monkeypatch.setattr(windows_reparse, "open_beneath", swap_then_open)
    env: dict[str, str] = {}

    with pytest.raises(OmnigentError, match="replaced its temporary folder"):
        codex_windows.use_session_temp(env, home)

    assert env == {}
    assert list(home.iterdir()) == []


@_WINDOWS_ONLY
def test_what_a_command_left_behind_does_not_stop_the_next_start(tmp_path: Path) -> None:
    from omnigent.inner import codex_windows

    home = tmp_path / "codex-home"
    home.mkdir()
    temp = codex_windows.session_temp_folder(home)
    temp.mkdir()
    (temp / ".in-use").mkdir()
    (temp / ".in-use-nobody-holds").write_text("")

    with (temp / ".in-use-held-elsewhere").open("w"):
        codex_windows.use_session_temp({}, home)
        try:
            left = {entry.name for entry in temp.iterdir()}
        finally:
            codex_windows.release_session_temp(home)

    assert {".in-use", ".in-use-held-elsewhere"} < left
    assert ".in-use-nobody-holds" not in left
    assert len(left) == 3  # with the new hold


@_WINDOWS_ONLY
def test_a_link_in_place_of_the_session_temp_folder_is_replaced(tmp_path: Path) -> None:
    from omnigent.inner import codex_windows
    from tests._helpers.windows_reparse_points import link_directory

    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "auth.json").write_text("login")
    temp = codex_windows.session_temp_folder(home)
    link_directory(temp, home)

    codex_windows.use_session_temp({}, home)
    try:
        assert not temp.is_junction()
        assert not (temp / "auth.json").exists()
        assert (home / "auth.json").read_text() == "login"
    finally:
        codex_windows.release_session_temp(home)
