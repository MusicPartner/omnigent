from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import psutil
import pytest

from omnigent.inner.datamodel import OSEnvSandboxSpec, OSEnvSpec, TerminalEnvSpec
from omnigent.runner.resource_registry import CLAUDE_NATIVE_TERMINAL_ROLE, SessionResourceRegistry
from omnigent.terminals import TerminalRegistry
from omnigent.terminals import psmux as psmux_module
from omnigent.terminals.backend import PsmuxTerminalInstance, PsmuxTerminalMuxBackend

# Polls of 0.1 s for a pane's first output: a cold PowerShell inside psmux can take
# several seconds on CI runners, so allow 15 s.
_PANE_OUTPUT_POLLS = 150


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows psmux test")
@pytest.mark.skipif(shutil.which("psmux") is None, reason="psmux not installed")
async def test_windows_psmux_backend_launch_send_read_close(tmp_path: Path) -> None:
    reg = TerminalRegistry(backend=PsmuxTerminalMuxBackend())
    spec = TerminalEnvSpec(
        command="powershell.exe",
        args=["-NoProfile", "-NoExit", "-Command", "Write-Output ready"],
        os_env=OSEnvSpec(
            type="caller_process",
            cwd=str(tmp_path),
            sandbox=OSEnvSandboxSpec(type="none"),
        ),
    )
    instance = await reg.launch("conv_psmux", "shell", "s1", spec)
    try:
        assert instance.running is True
        read: dict[str, object] = {}
        for _ in range(75):
            await asyncio.sleep(0.2)
            read = await instance.read()
            if "ready" in str(read.get("screen", "")):
                break
        assert "ready" in str(read.get("screen", ""))
        sent = await instance.send("Write-Output hi", keys="Enter")
        assert sent == {"status": "sent"}
        for _ in range(75):
            await asyncio.sleep(0.2)
            read = await instance.read()
            if "hi" in str(read.get("screen", "")):
                break
        assert "hi" in str(read.get("screen", ""))
        # psmux types the text as sent: no tmux escape in front of the last ";".
        await instance.send("Write-Output bye;", keys="Enter")
        lines: list[str] = []
        for _ in range(75):
            await asyncio.sleep(0.2)
            lines = [line.strip() for line in str((await instance.read())["screen"]).splitlines()]
            if "bye" in lines or "bye\\" in lines:
                break
        assert "bye" in lines, lines
    finally:
        await reg.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows psmux test")
@pytest.mark.skipif(shutil.which("psmux") is None, reason="psmux not installed")
async def test_windows_psmux_retains_dead_pane_output(tmp_path: Path) -> None:
    """A managed CLI exit keeps its final screen available for diagnosis."""
    reg = TerminalRegistry(backend=PsmuxTerminalMuxBackend())
    spec = TerminalEnvSpec(
        command="powershell.exe",
        args=["-NoProfile", "-Command", "Write-Output retained-output"],
        os_env=OSEnvSpec(
            type="caller_process",
            cwd=str(tmp_path),
            sandbox=OSEnvSandboxSpec(type="none"),
        ),
        keep_alive_after_exit=True,
    )
    try:
        instance = await reg.launch("conv_psmux_retained", "shell", "s1", spec)
        read: dict[str, object] = {}
        for _ in range(_PANE_OUTPUT_POLLS):
            await asyncio.sleep(0.1)
            read = await instance.read()
            if "retained-output" in str(read.get("screen", "")):
                break
        assert "retained-output" in str(read.get("screen", ""))
    finally:
        await reg.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows psmux test")
@pytest.mark.skipif(shutil.which("psmux") is None, reason="psmux not installed")
@pytest.mark.parametrize("features", [None, "claude_osc_status", "-claude_osc_status"])
async def test_windows_claude_role_launch_uses_supported_status_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, features: str | None
) -> None:
    """The real runner/backend path must launch the child without the POSIX relay."""
    monkeypatch.delenv("OMNIGENT_FEATURES", raising=False)
    if features is not None:
        monkeypatch.setenv("OMNIGENT_FEATURES", features)
    for key in (
        "HOME",
        "USERPROFILE",
        "OMNIGENT_CONFIG_HOME",
        "OMNIGENT_DATA_DIR",
        "PSMUX_DATA_DIR",
    ):
        root = tmp_path / key.lower()
        root.mkdir()
        monkeypatch.setenv(key, str(root))
    monkeypatch.setenv("PSMUX_NO_WARM", "1")
    reg = TerminalRegistry(backend=PsmuxTerminalMuxBackend())
    registry = SessionResourceRegistry(terminal_registry=reg)
    marker = tmp_path / "child-started"
    spec = TerminalEnvSpec(
        command=sys.executable,
        args=[
            "-c",
            # Stays running: a child that exits before the launch's liveness check reads as a
            # terminal that died during launch, which a loaded runner makes likely.
            "import sys, time; from pathlib import Path; Path(sys.argv[1]).write_text('started'); "
            "print('claude-role-fallback', flush=True); time.sleep(120)",
            str(marker),
        ],
        os_env=OSEnvSpec(
            type="caller_process", cwd=str(tmp_path), sandbox=OSEnvSandboxSpec(type="none")
        ),
        keep_alive_after_exit=True,
    )
    try:
        await registry.launch_required_terminal(
            "claude-fallback", "claude", "main", spec, resource_role=CLAUDE_NATIVE_TERMINAL_ROLE
        )
        instance = reg.get("claude-fallback", "claude", "main")
        assert instance is not None
        assert instance.program_status_app == (
            None if features == "-claude_osc_status" else "claude-code"
        )
        assert instance.program_status is None
        async with asyncio.timeout(10):
            while "claude-role-fallback" not in str((await instance.read()).get("screen", "")):
                await asyncio.sleep(0.02)
        assert marker.read_text() == "started"
    finally:
        await reg.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows psmux test")
@pytest.mark.skipif(shutil.which("psmux") is None, reason="psmux not installed")
async def test_windows_psmux_read_returns_plain_text_like_tmux(tmp_path: Path) -> None:
    # Readiness checks (e.g. Claude's prompt glyph, Codex's composer) parse plain pane text.
    reg = TerminalRegistry(backend=PsmuxTerminalMuxBackend())
    spec = TerminalEnvSpec(
        command=sys.executable,
        args=[
            "-c",
            (
                "import sys,time; "
                "sys.stdout.write('\\x1b[38;2;182;191;255mSELECTED\\x1b[0m\\n'); "
                "sys.stdout.flush(); time.sleep(30)"
            ),
        ],
        os_env=OSEnvSpec(
            type="caller_process",
            cwd=str(tmp_path),
            sandbox=OSEnvSandboxSpec(type="none"),
        ),
    )
    instance = await reg.launch("conv_psmux_ansi", "shell", "s1", spec)
    try:
        read: dict[str, object] = {}
        for _ in range(75):
            await asyncio.sleep(0.1)
            read = await instance.read()
            if "SELECTED" in str(read.get("screen", "")):
                break
        screen = str(read.get("screen", ""))
        assert "SELECTED" in screen
        assert "\x1b[" not in screen
    finally:
        await reg.shutdown()


async def test_psmux_read_is_one_plain_capture(tmp_path: Path) -> None:
    instance = PsmuxTerminalInstance(
        name="shell",
        session_key="s1",
        socket_path=tmp_path / "psmux.sock",
        private_dir=tmp_path,
        command="cmd.exe",
    )
    instance.running = True
    calls: list[tuple[str, ...]] = []

    async def tmux_output(*args: str) -> str:
        calls.append(args)
        if args[0] == "capture-pane":
            return "\x1b[38;2;182;191;255m/status\x1b[0m" if "-e" in args else "/status"
        if args[0] == "display-message":
            return "4,1"
        raise AssertionError(f"unexpected psmux command: {args}")

    instance._tmux_output = tmux_output  # type: ignore[method-assign]

    read = await instance.read()

    assert read["screen"] == "/status"
    assert calls == [("capture-pane", "-t", instance.tmux_target, "-p")]


def test_psmux_backend_rejects_outside_cwd_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(PsmuxTerminalMuxBackend, "validate_available", lambda self: None)
    root = tmp_path / "workspace"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    spec = TerminalEnvSpec(
        command="python",
        allow_cwd_override=True,
        os_env=OSEnvSpec(
            type="caller_process",
            cwd=str(root),
            sandbox=OSEnvSandboxSpec(type="none"),
        ),
    )
    with pytest.raises(ValueError, match="outside the allowed root"):
        PsmuxTerminalMuxBackend().create("shell", "s1", spec, cwd_override=str(outside))


@pytest.mark.parametrize("terminal_os_env", [None, "inherit"])
def test_psmux_backend_resolves_inherited_parent_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    terminal_os_env: str | None,
) -> None:
    monkeypatch.setattr(PsmuxTerminalMuxBackend, "validate_available", lambda self: None)
    parent_cwd = tmp_path / "parent-workspace"
    parent_cwd.mkdir()
    spec = TerminalEnvSpec(command="python", os_env=terminal_os_env)
    instance, cwd = PsmuxTerminalMuxBackend().create(
        "shell",
        "s1",
        spec,
        parent_os_env=OSEnvSpec(
            type="caller_process",
            cwd=str(parent_cwd),
            sandbox=OSEnvSandboxSpec(type="none"),
        ),
    )
    assert cwd == parent_cwd.resolve()
    # Claude caller settings are composed through the terminal's environment, so a
    # terminal without a parent environment still gets one.
    assert instance.os_env is not None
    assert Path(instance.os_env.cwd).resolve() == parent_cwd.resolve()
    instance.os_env.close()
    shutil.rmtree(instance.private_dir, ignore_errors=True)


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows psmux test")
@pytest.mark.skipif(shutil.which("psmux") is None, reason="psmux not installed")
async def test_windows_psmux_backend_strips_runner_auth_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.runner.identity import RUNNER_AUTH_SECRET_ENV_VARS

    output_path = tmp_path / "runner-auth-env.txt"
    secret_env = {name: f"leaked-{name}" for name in RUNNER_AUTH_SECRET_ENV_VARS}
    for name, value in secret_env.items():
        monkeypatch.setenv(name, value)
    quoted_names = ",".join(f"'{name}'" for name in sorted(RUNNER_AUTH_SECRET_ENV_VARS))
    quoted_output = str(output_path).replace("'", "''")
    command = (
        f"foreach ($name in @({quoted_names})) {{ "
        "$value = [Environment]::GetEnvironmentVariable($name); "
        "if ($null -eq $value) { $value = '' }; "
        f"Add-Content -LiteralPath '{quoted_output}' -Value \"$name=$value\" "
        "}; Write-Output ready; Start-Sleep -Seconds 30"
    )
    reg = TerminalRegistry(backend=PsmuxTerminalMuxBackend())
    spec = TerminalEnvSpec(
        command="powershell.exe",
        args=["-NoProfile", "-Command", command],
        env=dict(secret_env),
        os_env=OSEnvSpec(
            type="caller_process",
            cwd=str(tmp_path),
            sandbox=OSEnvSandboxSpec(type="none"),
        ),
    )
    try:
        await reg.launch("conv_psmux_secret", "shell", "s1", spec)
        lines: list[str] | None = None
        for _ in range(_PANE_OUTPUT_POLLS):
            try:
                lines = output_path.read_text().splitlines()
            except (FileNotFoundError, PermissionError):
                # Not written yet, or the pane's Add-Content still holds it open.
                lines = None
            if lines is not None and len(lines) == len(RUNNER_AUTH_SECRET_ENV_VARS):
                break
            await asyncio.sleep(0.1)
        assert lines == [f"{name}=" for name in sorted(RUNNER_AUTH_SECRET_ENV_VARS)]
    finally:
        await reg.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows psmux test")
@pytest.mark.skipif(shutil.which("psmux") is None, reason="psmux not installed")
async def test_windows_psmux_honors_env_unset_after_pane_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pane startup cannot reintroduce an explicitly excluded variable."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    output_path = tmp_path / "unset-result.txt"
    quoted_output = str(output_path).replace("'", "''")
    command = (
        "if (-not (Test-Path -LiteralPath Env:CLAUDE_CONFIG_DIR)) { "
        f"Set-Content -LiteralPath '{quoted_output}' -Value unset }} "
        f"else {{ Set-Content -LiteralPath '{quoted_output}' -Value set }}"
    )
    reg = TerminalRegistry(backend=PsmuxTerminalMuxBackend())
    spec = TerminalEnvSpec(
        command="powershell.exe",
        args=["-NoProfile", "-Command", command],
        env_unset=["CLAUDE_CONFIG_DIR"],
        os_env=OSEnvSpec(
            type="caller_process",
            cwd=str(tmp_path),
            sandbox=OSEnvSandboxSpec(type="none"),
        ),
        keep_alive_after_exit=True,
    )
    try:
        await reg.launch("conv_psmux_unset", "shell", "s1", spec)
        written: str | None = None
        for _ in range(_PANE_OUTPUT_POLLS):
            try:
                written = output_path.read_text().strip() or None
            except (FileNotFoundError, PermissionError):
                # Not written yet, or the pane's Set-Content still holds it open.
                written = None
            if written is not None:
                break
            await asyncio.sleep(0.1)
        assert written == "unset"
    finally:
        await reg.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows psmux test")
@pytest.mark.skipif(shutil.which("psmux") is None, reason="psmux not installed")
async def test_psmux_does_not_show_the_sign_in_its_program_got(tmp_path: Path) -> None:
    """``show-environment -g`` printed the token to every program that reaches the socket."""
    output_path = tmp_path / "token.txt"
    program = (
        "import os, sys, time\n"
        "open(sys.argv[1], 'w').write(os.environ.get('COPILOT_GITHUB_TOKEN', 'none'))\n"
        "time.sleep(60)\n"
    )
    reg = TerminalRegistry(backend=PsmuxTerminalMuxBackend())
    spec = TerminalEnvSpec(
        command=sys.executable,
        args=["-c", program, str(output_path)],
        env={"COPILOT_GITHUB_TOKEN": "example-token", "EXAMPLE_NAME": "kept"},
        os_env=OSEnvSpec(
            type="caller_process",
            cwd=str(tmp_path),
            sandbox=OSEnvSandboxSpec(type="none"),
        ),
    )
    try:
        instance = await reg.launch("conv_psmux_sign_in", "shell", "s1", spec)
        shown = await instance._tmux_output("show-environment", "-g")
        for _ in range(_PANE_OUTPUT_POLLS):
            if output_path.exists() and output_path.read_text():
                break
            await asyncio.sleep(0.1)
        assert output_path.read_text() == "example-token"
        assert "EXAMPLE_NAME=kept" in shown
        assert "example-token" not in shown
    finally:
        await reg.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows psmux test")
@pytest.mark.skipif(shutil.which("psmux") is None, reason="psmux not installed")
async def test_control_bridge_streams_a_psmux_pane(tmp_path: Path) -> None:
    """The browser attach uses upstream's control-mode bridge for psmux panes too."""
    from omnigent.terminals.control_bridge import bridge_tmux_control_to_websocket

    reg = TerminalRegistry(backend=PsmuxTerminalMuxBackend())
    spec = TerminalEnvSpec(
        command="powershell.exe",
        args=["-NoProfile", "-NoExit"],
        os_env=OSEnvSpec(
            type="caller_process", cwd=str(tmp_path), sandbox=OSEnvSandboxSpec(type="none")
        ),
    )
    instance = await reg.launch("conv_psmux_control", "shell", "s1", spec)

    class BrowserWebSocket:
        """Types one command once attached, then disconnects when its output arrives."""

        def __init__(self) -> None:
            self.output = b""
            self.echoed = asyncio.Event()
            self.frames: list[dict[str, object]] = [
                {"type": "websocket.receive", "text": '{"type":"resize","cols":100,"rows":30}'},
                {"type": "websocket.receive", "bytes": b"Write-Output via-control-mode\r"},
            ]

        async def send_bytes(self, data: bytes) -> None:
            self.output += data
            if b"via-control-mode\r\n" in self.output:
                self.echoed.set()

        async def send_text(self, data: str) -> None:
            del data

        async def receive(self) -> dict[str, object]:
            if self.frames:
                await asyncio.sleep(0.5)
                return self.frames.pop(0)
            await asyncio.wait_for(self.echoed.wait(), timeout=_PANE_OUTPUT_POLLS / 10)
            return {"type": "websocket.disconnect"}

        async def close(self, code: int = 1000, reason: str = "") -> None:
            del code, reason

    browser = BrowserWebSocket()
    try:
        await bridge_tmux_control_to_websocket(
            browser,  # type: ignore[arg-type]
            socket_path=str(instance.socket_path),
            tmux_target=instance.tmux_target,
            read_only=False,
        )
        assert browser.echoed.is_set()
    finally:
        await reg.shutdown()


def test_psmux_backend_missing_binary_error_is_actionable(monkeypatch: pytest.MonkeyPatch) -> None:
    import omnigent.terminals.backend as backend
    import omnigent.terminals.psmux as psmux

    monkeypatch.setattr(psmux, "IS_WINDOWS", True)
    monkeypatch.setattr(psmux, "psmux_on_path", lambda: None)
    with pytest.raises(RuntimeError, match="Install psmux"):
        backend.PsmuxTerminalMuxBackend().validate_available()


def test_psmux_backend_reexport_preserves_identity() -> None:
    import omnigent.terminals.backend as backend
    import omnigent.terminals.psmux as psmux

    assert backend.PsmuxTerminalMuxBackend is psmux.PsmuxTerminalMuxBackend
    assert backend.PsmuxTerminalInstance is psmux.PsmuxTerminalInstance


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows launcher test")
def test_psmux_python_launcher_preserves_argv_environment_and_exit_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launch_path = tmp_path / "launch.py"
    launch_path.write_text(psmux_module._PSMUX_CLEAN_ENV_SCRIPT, encoding="utf-8")
    output_path = tmp_path / "result.json"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "inherited-from-server")
    monkeypatch.setenv("OMNIGENT_PROBE_KEEP", "retained")
    # Isolated startup must ignore modules placed beside the launcher.
    (tmp_path / "subprocess.py").write_text("raise RuntimeError('shadowed')", encoding="utf-8")
    child_script = (
        "import json,os,pathlib,sys; "
        "pathlib.Path(sys.argv[1]).write_text(json.dumps({"
        "'argv':sys.argv[2:], 'unset':os.getenv('CLAUDE_CONFIG_DIR'), "
        "'kept':os.getenv('OMNIGENT_PROBE_KEEP')}), encoding='utf-8'); sys.exit(37)"
    )
    payload = [
        json.dumps({"permissionMode": "default", "command": 'echo hi 2>> "log file"'}),
        '& | ^ ! %PATH% > 2>> "quoted" Å',
        "",
        "space and trailing slash\\\\",
    ]
    completed = subprocess.run(
        [
            sys.executable,
            "-I",
            str(launch_path),
            "1",
            "CLAUDE_CONFIG_DIR",
            sys.executable,
            "-I",
            "-c",
            child_script,
            str(output_path),
            *payload,
        ],
        cwd=tmp_path,
        check=False,
    )

    assert completed.returncode == 37
    assert (tmp_path / "exit-status").read_text(encoding="ascii") == "37"
    result = json.loads(output_path.read_text(encoding="utf-8"))
    assert result == {"argv": payload, "unset": None, "kept": "retained"}
    assert os.environ["CLAUDE_CONFIG_DIR"] == "inherited-from-server"


@pytest.mark.parametrize("program_status_app", [None, "claude"])
@pytest.mark.parametrize("env_unset", [[], ["CLAUDE_CONFIG_DIR"]], ids=["inherit", "unset"])
async def test_psmux_launch_uses_isolated_absolute_python_wrapper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    program_status_app: str | None,
    env_unset: list[str],
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from omnigent.terminals import program_status

    monkeypatch.setattr(program_status, "program_status_relay_supported", lambda: True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "inherited")
    status_path = tmp_path / "program-status.json"
    status_path.write_text("stale", encoding="utf-8")
    instance = PsmuxTerminalInstance(
        name="shell",
        session_key="s1",
        socket_path=tmp_path / "psmux.sock",
        private_dir=tmp_path,
        command=sys.executable,
        args=['{"command":"echo Å & | ^ ! %PATH% 2>> \\\\"log file\\\\""}', ""],
        env_unset=env_unset,
        program_status_app=program_status_app,
    )
    proc = AsyncMock()
    proc.returncode = 0
    proc.communicate.return_value = (b"", b"")
    spawn = AsyncMock(return_value=proc)
    monkeypatch.setattr(
        psmux_module,
        "asyncio",
        SimpleNamespace(create_subprocess_exec=spawn, subprocess=asyncio.subprocess),
    )
    await instance.launch(cwd=tmp_path)

    call = spawn.call_args
    argv = call.args
    wrapper = argv[argv.index("--") + 1 :]
    expected = [shutil.which(sys.executable) or sys.executable, *instance.args]
    if program_status_app is not None:
        expected = [
            sys.executable,
            str(Path(program_status.__file__)),
            "--state-file",
            str(status_path),
            "--app",
            program_status_app,
            "--",
            *expected,
        ]
        assert isinstance(instance.program_status, program_status.ProgramStatusReader)
        assert instance.program_status.path == status_path
        assert not status_path.exists()
    else:
        assert instance.program_status is None
        assert status_path.read_text(encoding="utf-8") == "stale"
    if env_unset:
        expected = [
            sys.executable,
            "-I",
            str((tmp_path / "launch.py").resolve()),
            str(len(env_unset)),
            *env_unset,
            *expected,
        ]
        assert "CLAUDE_CONFIG_DIR" not in call.kwargs["env"]
        assert (tmp_path / "launch.py").read_text(
            encoding="utf-8"
        ) == psmux_module._PSMUX_CLEAN_ENV_SCRIPT
    else:
        assert call.kwargs["env"]["CLAUDE_CONFIG_DIR"] == "inherited"
        assert not (tmp_path / "launch.py").exists()
    assert wrapper == tuple(expected)


@pytest.mark.parametrize(
    ("env_unset", "pane_env", "expected"),
    [
        (["CLAUDECODE"], {}, ["CLAUDECODE", "CLAUDE_CONFIG_DIR"]),
        (["CLAUDECODE"], {"CLAUDE_CONFIG_DIR": ""}, ["CLAUDECODE", "CLAUDE_CONFIG_DIR"]),
        (["CLAUDECODE"], {"CLAUDE_CONFIG_DIR": "C:/bridge/claude-config"}, ["CLAUDECODE"]),
        (["CLAUDE_CONFIG_DIR"], {}, ["CLAUDE_CONFIG_DIR"]),
        ([], {}, []),
    ],
    ids=["absent", "empty", "own-value", "already-listed", "no-wrapper"],
)
def test_psmux_launch_env_unset_pops_config_dir_only_without_a_pane_value(
    env_unset: list[str], pane_env: dict[str, str], expected: list[str]
) -> None:
    assert psmux_module.psmux_launch_env_unset(env_unset, pane_env) == expected


@pytest.mark.parametrize("routed", [True, False], ids=["routed", "own-login"])
async def test_psmux_claude_launch_keeps_a_routed_config_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, routed: bool
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from omnigent.runner.native.orchestration import _claude_terminal_env_unset

    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    config_dir = str(tmp_path / "claude-config")
    instance = PsmuxTerminalInstance(
        name="claude",
        session_key="s1",
        socket_path=tmp_path / "psmux.sock",
        private_dir=tmp_path,
        command=sys.executable,
        args=[],
        env={"CLAUDE_CONFIG_DIR": config_dir} if routed else {},
        env_unset=_claude_terminal_env_unset(None),
    )
    proc = AsyncMock()
    proc.returncode = 0
    proc.communicate.return_value = (b"", b"")
    spawn = AsyncMock(return_value=proc)
    monkeypatch.setattr(
        psmux_module,
        "asyncio",
        SimpleNamespace(create_subprocess_exec=spawn, subprocess=asyncio.subprocess),
    )
    await instance.launch(cwd=tmp_path)

    argv = spawn.call_args.args
    launch_path = str((tmp_path / "launch.py").resolve())
    wrapper = argv[argv.index(launch_path) + 1 :]
    popped = wrapper[1 : int(wrapper[0]) + 1]
    if routed:
        assert spawn.call_args.kwargs["env"]["CLAUDE_CONFIG_DIR"] == config_dir
        assert "CLAUDE_CONFIG_DIR" not in popped
    else:
        assert "CLAUDE_CONFIG_DIR" not in spawn.call_args.kwargs["env"]
        assert "CLAUDE_CONFIG_DIR" in popped


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows psmux test")
@pytest.mark.skipif(shutil.which("psmux") is None, reason="psmux not installed")
async def test_windows_psmux_preserves_json_argv_and_clears_existing_server_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("OMNIGENT_PROBE_UNSET", raising=False)
    output_path = tmp_path / "result.json"
    seed_path = tmp_path / "seed.json"
    seed = PsmuxTerminalInstance(
        name="seed",
        session_key="s1",
        socket_path=tmp_path / "psmux.sock",
        private_dir=tmp_path,
        command=sys.executable,
        args=[
            "-I",
            "-c",
            (
                "import json,os,pathlib,sys,time; "
                "pathlib.Path(sys.argv[1]).write_text(json.dumps({"
                "'config':os.getenv('CLAUDE_CONFIG_DIR'), "
                "'unset':os.getenv('OMNIGENT_PROBE_UNSET')})); time.sleep(60)"
            ),
            str(seed_path),
        ],
        env={"CLAUDE_CONFIG_DIR": "server-config", "OMNIGENT_PROBE_UNSET": "server-unset"},
    )
    payload = [
        json.dumps({"command": 'echo Å 2>> "log file"', "permissionMode": "default"}),
        '& | ^ ! %PATH% > 2>> "quoted"',
        "",
        "space and trailing slash\\",
    ]
    instance = PsmuxTerminalInstance(
        name="probe",
        session_key="s1",
        socket_path=seed.socket_path,
        private_dir=tmp_path,
        command=sys.executable,
        args=[
            "-I",
            "-c",
            (
                "import json,os,pathlib,sys; "
                "pathlib.Path(sys.argv[1]).write_text(json.dumps({"
                "'argv':sys.argv[2:], 'config':os.getenv('CLAUDE_CONFIG_DIR'), "
                "'unset':os.getenv('OMNIGENT_PROBE_UNSET'), 'cwd':os.getcwd()}), "
                "encoding='utf-8'); sys.exit(37)"
            ),
            str(output_path),
            *payload,
        ],
        env_unset=["CLAUDE_CONFIG_DIR", "OMNIGENT_PROBE_UNSET"],
        keep_alive_after_exit=True,
    )
    try:
        await seed.launch(cwd=tmp_path)
        for _ in range(100):
            if seed_path.exists():
                break
            await asyncio.sleep(0.1)
        seeded = json.loads(seed_path.read_text())
        # psmux can replace CLAUDE_CONFIG_DIR with an empty string in the pane.
        assert seeded["config"] in {"server-config", ""}
        assert seeded["unset"] == "server-unset"
        await instance._tmux("set-option", "-gq", "remain-on-exit", "on")
        await instance.launch(cwd=tmp_path)
        for _ in range(100):
            if output_path.exists():
                break
            await asyncio.sleep(0.1)
        assert json.loads(output_path.read_text(encoding="utf-8")) == {
            "argv": payload,
            "config": None,
            "unset": None,
            "cwd": str(tmp_path),
        }
        for _ in range(100):
            fields = await instance._tmux_output(
                "list-panes", "-t", instance.tmux_target, "-F", "#{pane_dead}"
            )
            if fields.strip() == "1":
                break
            await asyncio.sleep(0.1)
        assert fields.strip() == "1"
        await instance._refresh_exit_status()
        # psmux hardcodes the pane's wait-status fields; the status is the wrapper's record.
        assert instance.last_exit_status() == 37
        assert instance.last_exit_signal() is None
    finally:
        await instance.close()
        await seed.close()


_ENDING_PROGRAM = (
    "import os,pathlib,sys,time; "
    "pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); "
    "time.sleep(60 if sys.argv[2] == 'wait' else 1); sys.exit(int(sys.argv[2]))"
)


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows psmux test")
@pytest.mark.skipif(shutil.which("psmux") is None, reason="psmux not installed")
@pytest.mark.parametrize(
    ("ending", "wrapped"),
    [("0", True), ("3", True), ("kill-program", True), ("kill-pane", True), ("0", False)],
    ids=["status-0", "status-3", "program-killed", "pane-killed", "no-wrapper"],
)
async def test_real_psmux_exit_status_is_the_programs_own_or_unknown(
    tmp_path: Path, ending: str, wrapped: bool
) -> None:
    pid_path = tmp_path / "pid"
    killed = ending.startswith("kill")
    instance = PsmuxTerminalInstance(
        name="ending",
        session_key=ending,
        socket_path=tmp_path / "sock",
        private_dir=tmp_path,
        command=sys.executable,
        args=["-I", "-c", _ENDING_PROGRAM, str(pid_path), "wait" if killed else ending],
        env_unset=["OMNIGENT_PROBE_UNSET"] if wrapped else [],
        keep_alive_after_exit=True,
    )
    try:
        await instance.launch(cwd=tmp_path)
        if killed:
            for _ in range(_PANE_OUTPUT_POLLS):
                if pid_path.exists() and pid_path.read_text():
                    break
                await asyncio.sleep(0.1)
            pid = int(pid_path.read_text())
            if ending == "kill-pane":
                pid = int(
                    await instance._tmux_output(
                        "list-panes", "-t", instance.tmux_target, "-F", "#{pane_pid}"
                    )
                )
            psutil.Process(pid).kill()
        for _ in range(_PANE_OUTPUT_POLLS):
            if not await instance.is_alive():
                break
            await asyncio.sleep(0.1)
        assert await instance.is_alive() is False
        await instance._refresh_exit_status()
        status = instance.last_exit_status()
        if ending == "kill-program":
            assert status is not None
            assert status != 0
        elif ending == "kill-pane" or not wrapped:
            assert status is None
        else:
            assert status == int(ending)
    finally:
        await instance.close()


@pytest.mark.parametrize(
    ("record", "fields", "expected"),
    [
        ("0", "1|0|0", 0),
        ("3", "1|0|0", 3),
        ("3221225786", "1 0", 3221225786),
        ("0", "0|0|0", None),
        (None, "1|0|0", None),
        ("", "1|0|0", None),
        ("not a number", "1|0|0", None),
    ],
)
def test_psmux_exit_status_is_only_the_wrappers_record_of_a_dead_pane(
    tmp_path: Path, record: str | None, fields: str, expected: int | None
) -> None:
    instance = PsmuxTerminalInstance(
        name="probe", session_key="s", socket_path=tmp_path / "sock", private_dir=tmp_path
    )
    if record is not None:
        (tmp_path / "exit-status").write_text(record, encoding="ascii")
    assert instance._exit_status_is_pending(fields) is False
    assert instance.last_exit_status() == expected


async def test_psmux_launch_drops_the_record_of_an_earlier_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    (tmp_path / "exit-status").write_text("0", encoding="ascii")
    instance = PsmuxTerminalInstance(
        name="probe",
        session_key="s",
        socket_path=tmp_path / "sock",
        private_dir=tmp_path,
        command=sys.executable,
    )
    process = SimpleNamespace(returncode=0, communicate=AsyncMock(return_value=(b"", b"")))
    monkeypatch.setattr(
        psmux_module,
        "asyncio",
        SimpleNamespace(
            create_subprocess_exec=AsyncMock(return_value=process), subprocess=asyncio.subprocess
        ),
    )
    await instance.launch(cwd=tmp_path)
    assert not (tmp_path / "exit-status").exists()


async def test_psmux_launch_resolves_native_claude_before_spawning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from omnigent.inner import claude_windows

    shim = tmp_path / "claude.cmd"
    native = tmp_path / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
    native.parent.mkdir(parents=True)
    native.write_bytes(b"MZnative")
    instance = PsmuxTerminalInstance(
        name="claude",
        session_key="s",
        socket_path=tmp_path / "sock",
        private_dir=tmp_path,
        command="claude",
        args=['{"command":"echo 2>> log"}'],
    )
    monkeypatch.setattr(claude_windows, "resolve_cli_binary", lambda command: str(shim))
    process = SimpleNamespace(returncode=0, communicate=AsyncMock(return_value=(b"", b"")))
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(
        psmux_module,
        "asyncio",
        SimpleNamespace(create_subprocess_exec=spawn, subprocess=asyncio.subprocess),
    )
    await instance.launch(cwd=tmp_path)
    argv = spawn.call_args.args
    assert argv[argv.index("--") + 1 :] == (str(native), *instance.args)


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows psmux test")
@pytest.mark.skipif(shutil.which("psmux") is None, reason="psmux not installed")
async def test_windows_claude_bridge_controls_psmux_pane(tmp_path: Path) -> None:
    from omnigent.harnesses.claude_native import bridge

    instance = PsmuxTerminalInstance(
        name="bridge",
        session_key="s",
        socket_path=tmp_path / "sock",
        private_dir=tmp_path,
        command=sys.executable,
        env={"PYTHONIOENCODING": "utf-8"},
        args=[
            "-I",
            "-u",
            "-c",
            "import time; print('BRIDGE_READY'); print('ECHO:' + input()); time.sleep(60)",
        ],
    )
    socket = str(instance.socket_path)
    try:
        await instance.launch(cwd=tmp_path)
        for _ in range(100):
            pane = await asyncio.to_thread(bridge._capture_pane, socket, instance.tmux_target)
            if "BRIDGE_READY" in pane:
                break
            await asyncio.sleep(0.1)
        assert "BRIDGE_READY" in pane
        state = await asyncio.to_thread(bridge._claude_pane_state, socket, instance.tmux_target)
        assert state.alive is True
        message = "ping ; %PATH% Å"
        await asyncio.to_thread(
            bridge._run_tmux, socket, "send-keys", "-l", "-t", instance.tmux_target, message
        )
        await asyncio.to_thread(
            bridge._run_tmux, socket, "send-keys", "-t", instance.tmux_target, "Enter"
        )
        for _ in range(100):
            pane = await asyncio.to_thread(bridge._capture_pane, socket, instance.tmux_target)
            if "ECHO:" + message in pane:
                break
            await asyncio.sleep(0.1)
        assert "ECHO:" + message in pane
    finally:
        await instance.close()


@pytest.mark.parametrize("fields", ["0|0|0", "1|0|0"])
def test_psmux_does_not_infer_exit_status_or_signal_from_placeholders(
    tmp_path: Path, fields: str
) -> None:
    instance = PsmuxTerminalInstance(
        name="probe", session_key="s", socket_path=tmp_path / "sock", private_dir=tmp_path
    )
    instance._remember_exit_status(fields.replace("|", " "))
    assert instance._exit_status_is_pending(fields) is False
    assert instance.last_exit_status() is None
    assert instance.last_exit_signal() is None


@pytest.mark.parametrize("detection", ["is_alive", "async_watcher", "threaded_watcher"])
async def test_psmux_dead_pane_keeps_exit_status_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, detection: str
) -> None:
    from threading import Event
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from omnigent.inner import terminal as terminal_module

    instance = PsmuxTerminalInstance(
        name="probe",
        session_key="s",
        socket_path=tmp_path / "sock",
        private_dir=tmp_path,
        running=True,
        keep_alive_after_exit=True,
    )

    def output(*args: str) -> str:
        if args[0] == "list-panes":
            return "1|0|0\n" if args[-1] == terminal_module._PANE_EXIT_STATUS_FORMAT else "1 0\n"
        if args[0] == "display-message":
            return "0 10000\nretained final output\n"
        if args[0] == "capture-pane":
            return "retained final output\n"
        assert args[0] == "detach-client"
        return ""

    monkeypatch.setattr(instance, "_tmux_output", AsyncMock(side_effect=output))
    monkeypatch.setattr(instance, "_tmux_output_sync", output)
    process = SimpleNamespace(returncode=0, communicate=AsyncMock(return_value=(b"1 0\n", b"")))
    monkeypatch.setattr(
        terminal_module.asyncio, "create_subprocess_exec", AsyncMock(return_value=process)
    )
    monkeypatch.setattr(terminal_module, "_IDLE_POLL_INTERVAL_SECONDS", 0)
    exits: list[tuple[int | None, str | None]] = []

    def on_exit() -> None:
        exits.append((instance.last_exit_status(), instance.last_exit_signal()))

    stop_event = Event()
    try:
        if detection == "threaded_watcher":
            await asyncio.wait_for(
                asyncio.to_thread(
                    instance._idle_watch_loop_threaded,
                    stop_event,
                    on_exit=on_exit,
                    poll_interval_s=0,
                ),
                timeout=1,
            )
        elif detection == "async_watcher":
            await asyncio.wait_for(instance._idle_watch_loop(lambda: None, on_exit=on_exit), 1)
        else:
            assert await asyncio.wait_for(instance.is_alive(), timeout=1) is False
    finally:
        stop_event.set()

    assert instance.running is False
    assert instance.last_exit_status() is None
    assert instance.last_exit_signal() is None
    assert instance.last_exit_text() == "retained final output"
    assert exits == ([] if detection == "is_alive" else [(None, None)])


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows psmux test")
@pytest.mark.skipif(shutil.which("psmux") is None, reason="psmux not installed")
@pytest.mark.parametrize(
    "content",
    ["hello", "Å 日本語\nsecond\tline\\", "x" * 20_000],
    ids=["short", "unicode-multiline", "large"],
)
async def test_windows_claude_paste_targets_resumed_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    """A different pane's TMUX context cannot steal a resumed chat's buffer.

    The raw-stdin child advertises a Claude-shaped empty composer so the
    production clear-state guard can proceed; it does not emulate Claude.
    """
    from omnigent.harnesses.claude_native import bridge

    data_dir = tmp_path / "psmux-data"
    monkeypatch.setenv("PSMUX_DATA_DIR", str(data_dir))
    monkeypatch.setenv("PSMUX_NO_WARM", "1")
    for name in ("TMUX", "TMUX_PANE", "PSMUX_TARGET_SESSION", "PSMUX_TARGET_FULL"):
        monkeypatch.delenv(name, raising=False)
    reader = (
        "import ctypes,json,os,pathlib,sys\n"
        "kernel = ctypes.windll.kernel32\n"
        "kernel.GetStdHandle.restype = ctypes.c_void_p\n"
        "kernel.SetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]\n"
        "handle = kernel.GetStdHandle(-10)\n"
        "assert kernel.SetConsoleMode(handle, 0x0200)\n"
        "output = pathlib.Path(sys.argv[1])\n"
        "rule = '\\u2500' * 30\n"
        "sys.stdout.write('\\x1b[?2004hREADY\\n')\n"
        "sys.stdout.write(rule + '\\n')\n"
        "sys.stdout.write('❯ \\n')\n"
        "sys.stdout.write(rule + '\\n')\n"
        "sys.stdout.write('  ? for shortcuts\\n')\n"
        "sys.stdout.flush()\n"
        "pending = output.with_suffix('.ready.tmp')\n"
        "pending.write_text(os.environ['TMUX'], encoding='utf-8')\n"
        "pending.replace(output.with_suffix('.ready'))\n"
        "received = b''\n"
        "while True:\n"
        "    received += sys.stdin.buffer.read(1)\n"
        "    if b'\\x1b[201~' in received and received.endswith(b'\\r'):\n"
        "        pending = output.with_suffix('.json.tmp')\n"
        "        pending.write_text(json.dumps(received.decode('utf-8')), encoding='utf-8')\n"
        "        pending.replace(output)\n"
        "        break\n"
    )
    instances: list[PsmuxTerminalInstance] = []
    session_contexts: dict[str, str] = {}
    try:
        for name in ("resumed", "other"):
            private_dir = tmp_path / name
            private_dir.mkdir()
            instance = PsmuxTerminalInstance(
                name=name,
                session_key="paste-test",
                socket_path=private_dir / "psmux.sock",
                private_dir=private_dir,
                command=sys.executable,
                args=["-I", "-u", "-c", reader, str(private_dir / "received.json")],
                env={"PYTHONIOENCODING": "utf-8"},
                keep_alive_after_exit=True,
            )
            instances.append(instance)
            await instance.launch(cwd=tmp_path)
            ready_path = private_dir / "received.ready"
            context = ""
            for _ in range(100):
                try:
                    context = ready_path.read_text(encoding="utf-8").strip()
                except FileNotFoundError:
                    context = ""
                parts = context.rsplit(",", 2)
                if len(parts) == 3 and parts[0] and parts[1].isdecimal():
                    break
                await asyncio.sleep(0.1)
            assert ready_path.exists()
            assert len(parts) == 3 and parts[0] and parts[1].isdecimal(), (
                f"psmux child did not receive a valid TMUX context: {context!r}"
            )
            session_contexts[instance.tmux_target] = context

        resumed, other = instances
        monkeypatch.setenv("TMUX", session_contexts[other.tmux_target])
        monkeypatch.setattr(bridge, "_PASTE_COMMIT_TIMEOUT_S", 0.0)
        monkeypatch.setattr(bridge, "_PASTE_SETTLE_S", 0.0)
        paste_and_await_draft = bridge._paste_and_await_draft

        def paste_once(*args: Any, **kwargs: Any) -> tuple[bool, str, int, int, float]:
            # The raw-stdin child never renders a draft; claim it so the resume-recovery
            # path does not paste a second time.
            _, *rest = paste_and_await_draft(*args, **kwargs)
            return (True, *rest)

        monkeypatch.setattr(bridge, "_paste_and_await_draft", paste_once)
        await asyncio.to_thread(
            bridge._paste_and_submit,
            resumed.private_dir,
            str(resumed.socket_path),
            resumed.tmux_target,
            text=content,
            needle="",
        )
        output_path = resumed.private_dir / "received.json"
        for _ in range(100):
            if output_path.exists():
                break
            await asyncio.sleep(0.1)
        received = json.loads(output_path.read_text(encoding="utf-8"))
        payload = bridge._paste_payload_bytes(content).rstrip(b"\r").decode("utf-8")
        if payload.endswith("\\"):
            payload += "\r"
        clear_keys = "\x1b[107;5u" * 2 + "\x1b[117;5u" * 2
        # Raw stdin records keys that Claude would consume while clearing its composer.
        assert received == " " + clear_keys + "\x1b[200~" + payload + "\x1b[201~\r"
        assert not (other.private_dir / "received.json").exists()
        assert list(resumed.private_dir.glob("paste_*.bin")) == []
    finally:
        for instance in reversed(instances):
            await instance.close()


@pytest.mark.windows_only
async def test_psmux_sandboxed_pane_filters_inherited_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    monkeypatch.setattr(PsmuxTerminalMuxBackend, "validate_available", lambda self: None)
    monkeypatch.setenv("OMNIGENT_TEST_PANE_SECRET", "leaked")
    spec = TerminalEnvSpec(
        command=sys.executable,
        os_env=OSEnvSpec(
            type="caller_process",
            cwd=str(tmp_path),
            sandbox=OSEnvSandboxSpec(
                type="windows_jobobject", read_paths=[str(tmp_path)], write_paths=[str(tmp_path)]
            ),
        ),
    )
    instance, _ = PsmuxTerminalMuxBackend().create("shell", "s1", spec)
    try:
        assert isinstance(instance, PsmuxTerminalInstance)
        assert instance.pane_env_policy is not None and instance.pane_env_policy.active
        assert instance.sandbox_policy is None
        proc = AsyncMock()
        proc.returncode = 0
        proc.communicate.return_value = (b"", b"")
        spawn = AsyncMock(return_value=proc)
        monkeypatch.setattr(
            psmux_module,
            "asyncio",
            SimpleNamespace(create_subprocess_exec=spawn, subprocess=asyncio.subprocess),
        )
        await instance.launch(cwd=tmp_path)
        assert "OMNIGENT_TEST_PANE_SECRET" not in spawn.call_args.kwargs["env"]
    finally:
        shutil.rmtree(instance.private_dir, ignore_errors=True)


@pytest.mark.windows_only
def test_psmux_refused_sandbox_policy_removes_instance_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(PsmuxTerminalMuxBackend, "validate_available", lambda self: None)
    instance_dir = tmp_path / "instance"
    instance_dir.mkdir()
    monkeypatch.setattr(
        psmux_module, "tempfile", SimpleNamespace(mkdtemp=lambda prefix: str(instance_dir))
    )
    spec = TerminalEnvSpec(
        command=sys.executable,
        os_env=OSEnvSpec(
            type="caller_process",
            cwd=str(tmp_path),
            sandbox=OSEnvSandboxSpec(type="windows_jobobject", allow_network=False),
        ),
    )
    with pytest.raises(ValueError, match="network"):
        PsmuxTerminalMuxBackend().create("shell", "s1", spec)
    assert not instance_dir.exists()


@pytest.mark.windows_only
def test_psmux_create_failure_closes_the_os_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import MagicMock

    monkeypatch.setattr(PsmuxTerminalMuxBackend, "validate_available", lambda self: None)
    os_env = MagicMock(sandbox=None)
    monkeypatch.setattr(psmux_module, "create_os_environment", lambda *args, **kwargs: os_env)
    monkeypatch.setattr(
        psmux_module,
        "resolve_sandbox",
        lambda *args, **kwargs: (_ for _ in ()).throw(ValueError("unenforceable")),
    )
    spec = TerminalEnvSpec(
        command=sys.executable,
        os_env=OSEnvSpec(
            type="caller_process",
            cwd=str(tmp_path),
            sandbox=OSEnvSandboxSpec(type="windows_jobobject", allow_network=True),
        ),
    )
    with pytest.raises(ValueError, match="unenforceable"):
        PsmuxTerminalMuxBackend().create("shell", "s1", spec)
    os_env.close.assert_called_once_with()


async def test_psmux_launch_holds_the_upstream_launch_lock(tmp_path: Path) -> None:
    instance = PsmuxTerminalInstance(
        name="shell",
        session_key="s1",
        socket_path=tmp_path / "psmux.sock",
        private_dir=tmp_path,
        command=sys.executable,
    )
    assert instance._launch_lock.acquire(blocking=False)
    try:
        with pytest.raises(RuntimeError, match="already in progress"):
            await instance.launch(cwd=tmp_path)
    finally:
        instance._launch_lock.release()
