"""The Windows CLI keeps Swedish text intact in a cp1252 locale and guards shared state files."""

from __future__ import annotations

import contextlib
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from omnigent import windows_text_encoding, windows_utf8_mode
from omnigent._platform import IS_WINDOWS

windows_only = pytest.mark.skipif(not IS_WINDOWS, reason="Windows-only fork behaviour")

SWEDISH = "Räksmörgås åäö ÅÄÖ"
TRUST_TABLE = '[projects."C:/Users/Álvaro/repo"]\ntrust_level = "trusted"\n'


def _child_environment(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    import os

    environment = dict(os.environ)
    for name in ("PYTHONUTF8", "OMNIGENT_NO_UTF8_REEXEC", "OMNIGENT_UTF8_REEXEC"):
        environment.pop(name, None)
    return environment


@windows_only
def test_git_output_with_swedish_path_is_decoded(tmp_path: Path) -> None:
    repository = tmp_path / "Räksmörgås"
    repository.mkdir()
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    result = windows_text_encoding.git_text_run(
        ["rev-parse", "--show-toplevel"], str(repository), 30
    )
    assert Path(result.stdout.strip()) == repository


@pytest.mark.parametrize(
    ("orig_argv", "expected"),
    [
        (["python.exe", "C:/x/Scripts/omni.exe", "claude"], True),
        (["python.exe", "-I", "C:/x/Scripts/omnigent-script.py"], True),
        (["python", "-X", "dev", "-m", "omnigent", "server"], True),
        (["python", "-m", "omnigent.host.daemon"], False),
        (["python", "-m", "pytest"], False),
        (["python", "-c", "import omnigent"], False),
        (["python", "C:/x/omni_helper.py"], False),
    ],
)
def test_cli_invocation_detection(orig_argv: list[str], expected: bool) -> None:
    assert windows_utf8_mode.is_cli_invocation(orig_argv) is expected


@pytest.mark.parametrize(
    ("orig_argv", "expected"),
    [
        (["python.exe", "-X", "utf8", r"C:\x\Scripts\omni.EXE", "server", "-p"], ["server", "-p"]),
        (["python", "-X", "utf8", "-m", "omnigent.cli", "server"], ["server"]),
        (["python", "-m", "omnigent"], []),
        (["python", "-m", "pytest", "server"], None),
    ],
)
def test_cli_arguments_follow_the_script_or_module(
    orig_argv: list[str], expected: list[str] | None
) -> None:
    assert windows_utf8_mode.cli_arguments(orig_argv) == expected


@pytest.mark.parametrize(("user_value", "expected"), [(None, "1"), ("0", "0"), ("1", "1")])
def test_reexec_child_passes_utf8_mode_to_its_own_children(
    user_value: str | None, expected: str
) -> None:
    environ = {"PATH": "x"} if user_value is None else {"PATH": "x", "PYTHONUTF8": user_value}
    child = windows_utf8_mode.child_environment(environ)
    assert child["PYTHONUTF8"] == expected
    assert child["OMNIGENT_UTF8_REEXEC"] == "1"
    assert child["PATH"] == "x"


def test_utf8_command_keeps_every_original_argument() -> None:
    command = windows_utf8_mode.utf8_command(["python", "-I", "omni.exe", "a b", SWEDISH], "py")
    assert command == ["py", "-X", "utf8", "-I", "omni.exe", "a b", SWEDISH]


@windows_only
def test_cli_process_relaunches_in_utf8_mode_and_relays_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / "omni.py"
    script.write_text(
        "import sys\nimport omnigent\n"
        "print(sys.flags.utf8_mode, sys.argv[1:], flush=True)\nsys.exit(7)\n",
        encoding="utf-8",
    )
    environment = _child_environment(monkeypatch)
    environment["PYTHONPATH"] = str(Path(windows_utf8_mode.__file__).parents[1])
    result = subprocess.run(
        [sys.executable, str(script), "claude", SWEDISH],
        env=environment,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 7
    assert result.stdout.strip() == f"1 ['claude', '{SWEDISH}']"
    environment["OMNIGENT_NO_UTF8_REEXEC"] = "1"
    result = subprocess.run(
        [sys.executable, str(script)], env=environment, capture_output=True, text=True, check=False
    )
    assert result.stdout.startswith("0 ")


@windows_only
def test_token_file_lock_excludes_another_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent import cli_auth

    monkeypatch.setattr(cli_auth, "_token_file_path", lambda: tmp_path / "auth_tokens.json")
    with cli_auth._token_file_lock():
        probe = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, filelock;"
                "lock = filelock.FileLock(sys.argv[1]);"
                "\ntry:\n lock.acquire(timeout=0.3)\nexcept filelock.Timeout:\n sys.exit(3)",
                str(tmp_path / "auth_tokens.lock"),
            ],
            check=False,
        )
        assert probe.returncode == 3
    with cli_auth._token_file_lock():
        pass


@windows_only
def test_disabled_servers_can_be_toggled_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent import mcp_disabled_servers as disabled

    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    server = disabled.ServerKey("claude", "Räksmörgås-mcp")
    other = disabled.ServerKey("codex", "docs")
    errors: list[BaseException] = []

    def toggle(key: disabled.ServerKey) -> None:
        try:
            for _ in range(5):
                disabled.set_disabled(key, True)
                disabled.set_disabled(key, False)
            disabled.set_disabled(key, True)
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=toggle, args=(key,)) for key in (server, other)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert disabled.read_disabled_servers() == {server, other}
    disabled.set_disabled(server, False)
    assert disabled.read_disabled_servers() == {other}


@windows_only
def test_secret_files_are_owner_only_and_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent import windows_auth_tokens
    from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl
    from omnigent.onboarding import secrets as onboarding_secrets
    from omnigent.server import accounts_secret

    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("OMNIGENT_ACCOUNTS_COOKIE_SECRET", raising=False)
    onboarding_secrets._write_secrets_file({"anthropic": f"sk-{SWEDISH}"})
    secrets_file = Path(onboarding_secrets._secrets_path())
    _WindowsOwnerAcl().verify(secrets_file, directory=False)
    assert onboarding_secrets._read_secrets_file() == {"anthropic": f"sk-{SWEDISH}"}

    data_dir = tmp_path / "data"
    cookie = accounts_secret.load_or_generate_cookie_secret(data_dir)
    assert len(cookie) == 64
    assert accounts_secret.load_or_generate_cookie_secret(data_dir) == cookie
    cookie_file = data_dir / "accounts-cookie-secret"
    _WindowsOwnerAcl().verify(cookie_file, directory=False)

    def let_others_read() -> None:
        """Replace the file with one every signed-in user can read and change."""
        cookie_file.unlink()
        cookie_file.write_text(f"{cookie}\n", encoding="utf-8")
        grant = ["icacls", str(cookie_file), "/inheritance:r", "/grant", "*S-1-5-11:(M)"]
        subprocess.run(grant, check=True, capture_output=True)

    let_others_read()
    assert accounts_secret.load_or_generate_cookie_secret(data_dir) == cookie
    _WindowsOwnerAcl().verify(cookie_file, directory=False)
    let_others_read()

    class FailingAcl:
        def create_directory(self, path: Path) -> None:
            path.mkdir()

        def write_file(self, path: Path, data: bytes) -> None:
            raise OSError("access check failed")

    monkeypatch.setattr(windows_auth_tokens, "_owner_acl", FailingAcl)
    with pytest.raises(OSError, match="owner-only"):
        onboarding_secrets._write_secrets_file({"anthropic": "replacement"})
    assert onboarding_secrets._read_secrets_file() == {"anthropic": f"sk-{SWEDISH}"}
    with pytest.raises(OSError, match="owner-only"):
        accounts_secret.load_or_generate_cookie_secret(tmp_path / "other")
    with pytest.raises(OSError, match="owner-only"):
        accounts_secret.load_or_generate_cookie_secret(data_dir)


@windows_only
@pytest.mark.parametrize("obstacle", [None, "read-only", "held open", "no access lists"])
def test_restricting_a_shared_cookie_secret_warns_once_or_fails_clearly(
    obstacle: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from omnigent import windows_auth_tokens, windows_file_locks
    from omnigent.server import accounts_secret

    monkeypatch.delenv("OMNIGENT_ACCOUNTS_COOKIE_SECRET", raising=False)
    monkeypatch.setattr(windows_file_locks, "_REPLACE_ATTEMPTS", 1)
    cookie = "0123456789abcdef" * 4
    cookie_file = tmp_path / "accounts-cookie-secret"
    cookie_file.write_text(f"{cookie}\n", encoding="utf-8")
    caplog.set_level("WARNING")

    if obstacle is None:
        for _ in range(2):
            assert accounts_secret.load_or_generate_cookie_secret(tmp_path) == cookie
        [warning] = caplog.messages
        assert str(cookie_file) in warning
        assert "replace" in warning
        assert cookie not in caplog.text
        return

    class NoAccessLists:
        def write_file(self, path: Path, data: bytes) -> None:
            raise OSError("access lists are not supported")

    if obstacle == "read-only":
        cookie_file.chmod(0o444)
    if obstacle == "no access lists":
        monkeypatch.setattr(windows_auth_tokens, "_owner_acl", NoAccessLists)
    with (
        cookie_file.open("rb") if obstacle == "held open" else contextlib.nullcontext(),
        pytest.raises(OSError, match="owner-only") as failure,
    ):
        accounts_secret.load_or_generate_cookie_secret(tmp_path)
    cookie_file.chmod(0o644)
    assert str(cookie_file) in str(failure.value)
    assert "OMNIGENT_ACCOUNTS_COOKIE_SECRET" in str(failure.value)
    assert cookie not in str(failure.value) + caplog.text
    assert [path.name for path in tmp_path.iterdir()] == [cookie_file.name]
    assert cookie_file.read_text(encoding="utf-8").strip() == cookie
