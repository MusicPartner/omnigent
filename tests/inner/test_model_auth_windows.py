"""Credential-helper process tests that run a Python helper instead of a POSIX shell script.

The upstream tests in ``test_model_auth.py`` drive the helper through ``#!/bin/sh``
scripts, which Windows cannot execute. These variants keep the same process contract
(fixed argv, hermetic environment, owned process group, cancellation cleanup) by
running the current interpreter as the trusted helper.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

from omnigent.inner import model_auth
from omnigent.inner._proc import process_alive
from omnigent.inner.model_auth import _TrustedExecutable, mint_profile_token

_HOST = "https://workspace.example.com"
_PROFILE = "agent-profile"


def _trusted_python() -> _TrustedExecutable:
    executable = Path(sys.executable).resolve()
    info = executable.stat()
    return _TrustedExecutable(executable, (info.st_dev, info.st_ino))


def _use_helper_script(monkeypatch: pytest.MonkeyPatch, script: Path) -> None:
    # Keep the validated profile argv and only swap the program that receives it.
    profile_argv = model_auth._profile_token_argv

    def _argv(path: Path, *, host: str, profile: str) -> list[str]:
        return [str(path), str(script), *profile_argv(path, host=host, profile=profile)[1:]]

    monkeypatch.setattr(model_auth, "_profile_token_argv", _argv)


def test_provenance_check_fails_closed_without_posix_uids(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Windows has no os.getuid, so helper ownership cannot be proven.
    monkeypatch.delattr(os, "getuid", raising=False)

    with pytest.raises(PermissionError, match="cannot be verified"):
        model_auth._validate_provenance_chain(tmp_path)


async def test_profile_mint_without_posix_uids_requires_authentication(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    helper = tmp_path / "auth-helper"
    helper.write_text("", encoding="utf-8")
    monkeypatch.setattr(model_auth.shutil, "which", lambda name: str(helper))
    monkeypatch.delattr(os, "getuid", raising=False)

    with pytest.raises(model_auth.ProviderAuthRequired):
        await mint_profile_token(host=_HOST, profile=_PROFILE)


async def test_python_helper_gets_fixed_argv_and_hermetic_environment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    args_file = tmp_path / "args"
    env_file = tmp_path / "env"
    script = tmp_path / "helper.py"
    script.write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        f"Path({str(args_file)!r}).write_text(chr(10).join(sys.argv[1:]), encoding='utf-8')\n"
        f"Path({str(env_file)!r}).write_text("
        "chr(10).join(k + '=' + v for k, v in os.environ.items()), encoding='utf-8')\n"
        "sys.stdout.buffer.write(b'opaque-token-value' + bytes([10]))\n",
        encoding="utf-8",
    )
    _use_helper_script(monkeypatch, script)
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "CURL_HOME",
        "COOKIE",
        "DATABRICKS_CONFIG_FILE",
    ):
        monkeypatch.setenv(name, "attacker-controlled")

    token = await mint_profile_token(host=_HOST, profile=_PROFILE, _executable=_trusted_python())

    assert token == "opaque-token-value"
    assert args_file.read_text(encoding="utf-8").splitlines() == [
        "auth-token",
        "--host",
        _HOST,
        "--profile",
        _PROFILE,
        "--force-refresh",
    ]
    child_env = env_file.read_text(encoding="utf-8")
    assert "attacker-controlled" not in child_env
    assert f"NETRC={os.devnull}" in child_env


async def test_python_helper_gets_an_owned_process_group(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    script = tmp_path / "helper.py"
    script.write_text("import sys\nsys.stdout.buffer.write(b'opaque-token-value' + bytes([10]))\n")
    _use_helper_script(monkeypatch, script)
    original = asyncio.create_subprocess_exec
    observed_kwargs: dict[str, object] = {}

    async def _spawn(*argv: str, **kwargs: object) -> asyncio.subprocess.Process:
        observed_kwargs.update(kwargs)
        return await original(*argv, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _spawn)

    token = await mint_profile_token(host=_HOST, profile=_PROFILE, _executable=_trusted_python())

    assert token == "opaque-token-value"
    if os.name == "posix":
        assert observed_kwargs["start_new_session"] is True
    else:
        assert "creationflags" in observed_kwargs


async def test_cancelled_python_helper_mint_terminates_helper(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    started = tmp_path / "started"
    script = tmp_path / "helper.py"
    script.write_text(
        "import time\n"
        "from pathlib import Path\n"
        f"Path({str(started)!r}).write_text('ready', encoding='utf-8')\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    _use_helper_script(monkeypatch, script)
    original_spawn = asyncio.create_subprocess_exec
    helpers: list[asyncio.subprocess.Process] = []

    async def _spawn(*argv: str, **kwargs: object) -> asyncio.subprocess.Process:
        helper = await original_spawn(*argv, **kwargs)
        helpers.append(helper)
        return helper

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _spawn)
    mint = asyncio.create_task(
        mint_profile_token(host=_HOST, profile=_PROFILE, _executable=_trusted_python())
    )
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 15
        while not started.exists():
            if mint.done():
                await mint
            if loop.time() >= deadline:
                pytest.fail("credential helper did not reach its ready marker")
            await asyncio.sleep(0.01)

        assert len(helpers) == 1
        helper_pid = helpers[0].pid
        mint.cancel()
        with pytest.raises(asyncio.CancelledError):
            await mint
        await asyncio.wait_for(helpers[0].wait(), timeout=5)
        assert not process_alive(helper_pid)
    finally:
        if not mint.done():
            mint.cancel()
            with pytest.raises(asyncio.CancelledError):
                await mint
        for helper in helpers:
            if helper.returncode is None:
                helper.kill()
                await helper.wait()
