"""Windows Copilot provider token minting and the Databricks gateway refusal."""

from __future__ import annotations

import asyncio
import contextlib
import shlex
import sys
import textwrap
import time
from pathlib import Path

import psutil
import pytest

from omnigent.inner import copilot_executor, pi_windows_auth, windows_codex_auth
from omnigent.inner import copilot_gateway_windows as guard
from omnigent.inner.model_credential import static_printf_secret
from omnigent.inner.windows_static_key import env_var_name
from omnigent.native.shell import shell_join
from omnigent.windows_exec import path_only_cmd_argv


def test_windows_refuses_a_session_that_requests_the_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(guard, "IS_WINDOWS", True)
    monkeypatch.setenv("HARNESS_COPILOT_GATEWAY", "true")
    resolve = guard.wrap_resolve_gateway_config(lambda: "gateway-config")

    with pytest.raises(RuntimeError, match="not supported on Windows"):
        resolve()


def test_windows_resolves_no_gateway_when_none_is_requested(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(guard, "IS_WINDOWS", True)
    monkeypatch.setenv("HARNESS_COPILOT_GATEWAY", "")

    assert guard.wrap_resolve_gateway_config(lambda: None)() is None


def test_other_platforms_pass_the_gateway_through(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard, "IS_WINDOWS", False)
    monkeypatch.setenv("HARNESS_COPILOT_GATEWAY", "true")

    assert guard.wrap_resolve_gateway_config(lambda: "gateway-config")() == "gateway-config"


def test_windows_reports_no_default_databricks_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard, "IS_WINDOWS", True)

    assert guard.wrap_default_provider(lambda config=None: "provider")({}) is None


def test_other_platforms_keep_the_default_databricks_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(guard, "IS_WINDOWS", False)

    assert guard.wrap_default_provider(lambda config=None: "provider")({}) == "provider"


@pytest.mark.parametrize(
    ("command", "key"),
    [
        (f"printf %s {shlex.quote(key)}", key)
        for key in ("sk-abc", "a b", "it's", "$HOME", "~", "a*b", "${K:-x}")
    ]
    + [
        ('printf %s "$API_KEY"', None),
        ("printf %s ~/key", None),
        ("printf %s *", None),
        ("printf %s ${K:-x}", None),
        ("printf  %s  sk-abc", None),
        ("printf %s 'a'b", None),
        ("printf %s ''", None),
        ("printf fixture-key", None),
        ("printf %s a b", None),
        ("echo sk-abc", None),
        ("printf %s 'unbalanced", None),
    ],
)
def test_static_key_reads_only_the_generated_form(command: str, key: str | None) -> None:
    assert static_printf_secret(command) == key


@pytest.mark.parametrize(
    ("command", "name"),
    [
        ('printf %s "$API_KEY"', "API_KEY"),
        ('printf %s "$_k1"', "_k1"),
        ("printf %s '$API_KEY'", None),
        ("printf %s $API_KEY", None),
        ('printf %s "${API_KEY}"', None),
        ('printf %s "$API_KEY" extra', None),
        ('printf  %s "$API_KEY"', None),
    ],
)
def test_env_var_name_reads_only_the_quoted_variable_form(command: str, name: str | None) -> None:
    assert env_var_name(command) == name


@pytest.mark.parametrize(
    ("command", "argv_tail"),
    [
        ("printf %s '~'", "import sys; sys.stdout.write('~')"),
        ("printf %s '$HOME'", "import sys; sys.stdout.write('$HOME')"),
    ],
)
def test_the_codex_helper_shares_the_static_key_rule(command: str, argv_tail: str) -> None:
    assert windows_codex_auth.auth_command_argv(command)[-1] == argv_tail


@pytest.mark.parametrize(
    "command", ["printf %s ~", "printf %s ~/key", "printf %s *", "printf %s a b"]
)
def test_the_codex_helper_leaves_other_printf_commands_to_the_shell(command: str) -> None:
    assert windows_codex_auth.auth_command_argv(command) == path_only_cmd_argv(command)


@pytest.fixture
def windows_mint(monkeypatch: pytest.MonkeyPatch):
    """The Windows-wrapped minter with a short deadline, as the executor module calls it."""
    monkeypatch.setattr(guard, "IS_WINDOWS", True)
    monkeypatch.setattr(copilot_executor, "_GATEWAY_AUTH_TIMEOUT_S", 5.0)
    return guard.wrap_mint_gateway_token(copilot_executor, copilot_executor._mint_gateway_token)


def _python(script: str) -> str:
    return shell_join([sys.executable, "-c", script])


async def test_a_command_prints_the_token(windows_mint) -> None:
    assert await windows_mint(_python("print('  tok  ')")) == "tok"


@pytest.fixture
def no_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """No `sh` or `printf` on PATH, and any attempt to start a process fails the test."""

    async def _no_process(*args: object, **kwargs: object) -> None:
        raise AssertionError("this command must not start a process")

    monkeypatch.setattr(guard, "run_auth_command_windows", _no_process)
    monkeypatch.setenv("PATH", "")


@pytest.mark.usefixtures("no_process")
async def test_a_static_key_needs_no_process(windows_mint) -> None:
    assert await windows_mint("printf %s 'sk-test key'") == "sk-test key"


@pytest.mark.usefixtures("no_process")
async def test_a_printf_variable_is_read_from_the_environment(
    windows_mint, monkeypatch: pytest.MonkeyPatch
) -> None:
    """cmd.exe does not expand `$VAR`, so a `printf` on PATH would print the literal text."""
    monkeypatch.setenv("OMNIGENT_TEST_KEY", " sk-from-env\n")
    monkeypatch.delenv("OMNIGENT_UNSET_KEY", raising=False)

    assert await windows_mint('printf %s "$OMNIGENT_TEST_KEY"') == "sk-from-env"
    with pytest.raises(RuntimeError, match="returned no token") as failure:
        await windows_mint('printf %s "$OMNIGENT_UNSET_KEY"')
    assert "$OMNIGENT_UNSET_KEY" not in str(failure.value)


@pytest.mark.parametrize("command", ["printf %s ~/key", "printf %s *", "printf %s a b"])
async def test_any_other_printf_command_goes_to_the_shell(
    windows_mint, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    ran: list[str] = []

    async def _fails(command: str, **kwargs: object) -> tuple[int, str]:
        ran.append(command)
        return 1, ""

    monkeypatch.setattr(guard, "run_auth_command_windows", _fails)
    monkeypatch.setenv("PATH", "")

    with pytest.raises(RuntimeError, match="returned no token"):
        await windows_mint(command)
    assert ran == [command]


@pytest.mark.parametrize(
    "script",
    [
        "import sys; print('partial-secret-output'); sys.exit(1)",
        "print('  ')",
    ],
)
async def test_a_failed_or_empty_command_raises_without_its_output(
    windows_mint, script: str
) -> None:
    with pytest.raises(
        RuntimeError, match="the Databricks gateway token command returned no token"
    ) as failure:
        await windows_mint(_python(script))

    assert "partial-secret-output" not in str(failure.value)
    assert "databricks auth login" in str(failure.value)


async def test_a_provider_names_itself_and_its_fix(windows_mint) -> None:
    with pytest.raises(
        RuntimeError, match=r"the Copilot model provider token command.*check the key"
    ):
        await windows_mint(
            _python("import sys; sys.exit(1)"),
            source="the Copilot model provider",
            fix="check the key",
        )


_SPAWN_GRANDCHILD = textwrap.dedent(
    """
    import os, subprocess, sys, time
    grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    with open(sys.argv[1], "w") as handle:
        handle.write(f"{os.getpid()} {grandchild.pid}")
    time.sleep(120)
    """
)


def _tree_command(tmp_path: Path) -> tuple[str, Path]:
    script = tmp_path / "spawn_tree.py"
    script.write_text(_SPAWN_GRANDCHILD)
    pids = tmp_path / "pids"
    return shell_join([sys.executable, str(script), str(pids)]), pids


async def _tree_pids(pids: Path) -> list[int]:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        found = pids.read_text().split() if pids.exists() else []
        if len(found) == 2:
            return [int(pid) for pid in found]
        await asyncio.sleep(0.05)
    raise AssertionError("the command never started its child")


async def _assert_gone(pids: list[int]) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and any(psutil.pid_exists(pid) for pid in pids):
        await asyncio.sleep(0.05)
    assert not [pid for pid in pids if psutil.pid_exists(pid)]


async def test_a_timeout_kills_the_whole_tree(windows_mint, tmp_path: Path) -> None:
    command, pids = _tree_command(tmp_path)

    with pytest.raises(RuntimeError, match="token command timed out"):
        await windows_mint(command)

    await _assert_gone(await _tree_pids(pids))


async def test_a_cancel_kills_the_whole_tree_and_propagates(
    windows_mint, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(copilot_executor, "_GATEWAY_AUTH_TIMEOUT_S", 120.0)
    command, pids = _tree_command(tmp_path)
    task = asyncio.ensure_future(windows_mint(command))
    tree = await _tree_pids(pids)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    await _assert_gone(tree)


_DETACH_GRANDCHILD = textwrap.dedent(
    """
    import os, subprocess, sys
    kwargs = {"creationflags": 0x208} if os.name == "nt" else {"start_new_session": True}
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"], stdout=1, **kwargs
    )
    open(sys.argv[1], "w").write(str(child.pid))
    """
)


@pytest.mark.parametrize("cancel", [False, True], ids=["timeout", "cancel"])
async def test_a_detached_grandchild_holding_the_pipe_does_not_hold_the_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cancel: bool
) -> None:
    """The shell exits at once, so only the pipe the grandchild keeps open is left to wait on."""
    monkeypatch.setattr(pi_windows_auth, "_REAP_TIMEOUT_S", 1.0)
    script = tmp_path / "detach.py"
    script.write_text(_DETACH_GRANDCHILD)
    pidfile = tmp_path / "grandchild"
    command = shell_join([sys.executable, str(script), str(pidfile)])
    started = time.monotonic()
    call = asyncio.ensure_future(
        pi_windows_auth.run_auth_command_windows(command, timeout_s=60 if cancel else 1)
    )
    try:
        if cancel:
            async with asyncio.timeout(20):
                while not pidfile.exists() or not pidfile.read_text():
                    await asyncio.sleep(0.05)
            call.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else TimeoutError):
            await call
        assert time.monotonic() - started < 15
    finally:
        if pidfile.exists():
            with contextlib.suppress(psutil.NoSuchProcess):
                psutil.Process(int(pidfile.read_text())).kill()


async def test_other_platforms_use_the_upstream_minter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard, "IS_WINDOWS", False)

    async def original(command: str, **kwargs: object) -> str:
        return f"upstream:{command}"

    assert await guard.wrap_mint_gateway_token(copilot_executor, original)("cmd") == "upstream:cmd"
