"""Windows-only Codex CLI resolution: prefer the native binary behind npm shims."""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import os
import shlex
import uuid
from collections.abc import Callable, Mapping, MutableMapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnigent._platform import IS_WINDOWS, resolve_cli_binary
from omnigent.inner.claude_windows import package_of_shim, prefer_native_claude_exe
from omnigent.inner.codex_windows_env import codex_hook_command_line
from omnigent.inner.windows_powershell import prepare_native_powershell_env
from omnigent.native import shell as native_shell
from omnigent.windows_file_locks import write_bytes_atomically

_logger = logging.getLogger(__name__)


def prefer_native_codex_exe(resolved: str, *, on_path: bool = True) -> str | None:
    """Resolve an npm or pnpm ``.cmd``/``.bat`` codex shim to the native binary.

    :param resolved: Path returned by :func:`resolve_cli_binary` for ``"codex"``.
    :param on_path: Whether a ``codex.exe`` on ``PATH`` may stand in when the shim has
        none below it; ``False`` for a configured path, which names one installation.
    :returns: A native ``codex.exe`` path, or ``None`` for a shim without one: Windows runs a
        batch file through ``cmd.exe``, where a quote and ``&`` in an argument run a command.
    """
    path = Path(resolved)
    if path.suffix.lower() not in {".cmd", ".bat"}:
        return resolved

    # Passing TOML/JSON-valued ``-c`` arguments through an npm batch shim lets
    # cmd.exe split their embedded spaces. The npm package ships the real Rust
    # binary below the shim; invoke it directly so argv reaches Codex unchanged.
    package_root = package_of_shim(path, "@openai/codex")
    try:
        native_candidates = [
            *sorted(package_root.glob("**/vendor/**/codex.exe")),
            # pnpm links the package to a folder that also holds the one with the binary.
            *package_root.resolve().parent.glob("codex-win32-*/vendor/**/codex.exe"),
        ]
    except OSError:
        native_candidates = []
    for candidate in native_candidates:
        if candidate.is_file():
            return str(candidate)

    native_on_path = resolve_cli_binary("codex.exe") if on_path else None
    if native_on_path is None:
        _logger.warning(lone_batch_file(resolved))
    return native_on_path


def lone_batch_file(resolved: str) -> str:
    # The chat keeps the first 256 characters, so the remedy comes first.
    return (
        "Codex was not started. Install it again (npm install -g @openai/codex@latest) or set "
        "OMNIGENT_CODEX_PATH to a codex.exe, then start the session again. "
        f"{resolved} is only a batch file, and Windows could run parts of its arguments as "
        "commands."
    )


def refused_codex() -> str | None:
    """What to tell the person when the only Codex here is a batch file."""
    if not IS_WINDOWS:
        return None
    resolved = resolve_cli_binary("codex", env_var="OMNIGENT_CODEX_PATH")
    if resolved is None or prefer_native_codex_exe(resolved) is not None:
        return None
    return lone_batch_file(resolved)


def wrap_build_server(original: Callable[..., Any]) -> Callable[..., Any]:
    """Say why a Codex terminal does not start when the only Codex is a batch file."""

    @functools.wraps(original)
    def build_codex_native_server(*args: Any, **kwargs: Any) -> Any:
        try:
            return original(*args, **kwargs)
        except ImportError as exc:
            from omnigent.errors import ErrorCode, OmnigentError

            if (message := refused_codex()) is None:
                raise
            raise OmnigentError(message, code=ErrorCode.HARNESS_NOT_CONFIGURED) from exc

    return build_codex_native_server


def wrap_cli_missing_message(original: Callable[[Any], str]) -> Callable[[Any], str]:
    """The same reason for a Codex SDK session."""

    @functools.wraps(original)
    def _cli_missing_message(self: Any) -> str:
        return refused_codex() or original(self)

    return _cli_missing_message


def wrap_harness_cli_binary(original: Callable[[str], str | None]) -> Callable[[str], str | None]:
    """Report Codex or Claude as missing when all there is of it is a batch file."""

    @functools.wraps(original)
    def harness_cli_binary(key: str) -> str | None:
        from omnigent.onboarding.provider_config import ANTHROPIC_FAMILY, OPENAI_FAMILY

        resolved = original(key)
        if not IS_WINDOWS or resolved is None:
            return resolved
        if key == OPENAI_FAMILY:
            return prefer_native_codex_exe(resolved)
        if key == ANTHROPIC_FAMILY:
            native = prefer_native_claude_exe(resolved)
            return None if Path(native).suffix.lower() in {".cmd", ".bat"} else native
        return resolved

    return harness_cli_binary


CODEX_WINDOWS_SANDBOX_ENV_VAR = "OMNIGENT_CODEX_WINDOWS_SANDBOX"


def native_codex_windows_sandbox(env: Mapping[str, str] | None = None) -> str | None:
    """Resolve the host's explicit sandbox override for native Omnigent sessions."""
    if not IS_WINDOWS:
        return None
    value = (os.environ if env is None else env).get(CODEX_WINDOWS_SANDBOX_ENV_VAR)
    if value is None:
        return None
    if value not in {"elevated", "unelevated"}:
        raise ValueError(f"{CODEX_WINDOWS_SANDBOX_ENV_VAR} must be 'elevated' or 'unelevated'")
    return value


def wrap_find_codex_cli(original: Callable[[], str | None]) -> Callable[[], str | None]:
    """Return ``original`` preferring the native codex binary over npm shims on Windows."""

    @functools.wraps(original)
    def _find_codex_cli() -> str | None:
        resolved = original()
        if not IS_WINDOWS or resolved is None:
            return resolved
        return prefer_native_codex_exe(resolved)

    return _find_codex_cli


def wrap_clean_codex_env(original: Callable[..., dict[str, str]]) -> Callable[..., dict[str, str]]:
    """Return ``original`` preferring a native PowerShell on PATH."""

    @functools.wraps(original)
    def _clean_codex_env(*args: Any, **kwargs: Any) -> dict[str, str]:
        env = original(*args, **kwargs)
        return prepare_native_powershell_env(env, installation_env=os.environ)

    return _clean_codex_env


def wrap_router_hook_command(original: Callable[..., str]) -> Callable[..., str]:
    """Return ``original`` with the hook command re-quoted for Windows."""

    @functools.wraps(original)
    def _codex_router_hook_command(*args: Any, **kwargs: Any) -> str:
        # The POSIX join round-trips exactly, so re-quote the same argv for Windows.
        command = original(*args, **kwargs)
        if not native_shell.IS_WINDOWS:
            return command
        return codex_hook_command_line(shlex.split(command))

    return _codex_router_hook_command


# Upstream symlinks auth.json into private Codex homes, falling back to a copy without symlink
# rights. Codex replaces auth.json by rename on refresh, severing hard links, so each launch
# syncs the newer login then links the pair (symlink if allowed, else hard link).
_SYNCED_CREDENTIALS = ("auth.json",)
_SOURCE_RECORD = ".omnigent-codex-source"


def _login(path: Path) -> tuple[str, datetime] | None:
    """The account and refresh time of a Codex ChatGPT login, or ``None`` for anything else."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        account = document["tokens"]["account_id"]
        refreshed = datetime.fromisoformat(document["last_refresh"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if refreshed.tzinfo is None:  # Naive and aware stamps cannot be compared.
        refreshed = refreshed.replace(tzinfo=UTC)
    return (account, refreshed) if isinstance(account, str) and account else None


def sync_private_credentials(target_dir: Path, source_dir: Path) -> None:
    """Keep a private home's credentials and the real Codex home's in step without symlink rights.

    A private login of the same account that Codex refreshed later (``last_refresh``) is written
    back first; any other private login (older, or another account the user has since logged out
    of) is replaced, as upstream's symlink would follow the real home. Non-login files stay.
    The pair is then linked: a symlink when Windows allows one (Developer Mode is optional),
    else a hard link, which needs no privilege. When neither works, upstream copies the file.
    """
    for name in _SYNCED_CREDENTIALS:
        private, source = target_dir / name, source_dir / name
        try:
            if not source.is_file() or private.is_symlink():
                continue
            if private.is_file():
                if os.path.samefile(private, source):
                    continue
                private_login, source_login = _login(private), _login(source)
                if not private_login or not source_login:
                    continue
                if private_login[0] == source_login[0] and private_login[1] > source_login[1]:
                    # One try: who holds the file open may be storing a newer login. This one
                    # then stays here for the next start.
                    write_bytes_atomically(source, private.read_bytes(), attempts=1)
                private.unlink()
            try:
                private.symlink_to(source)
                continue
            except OSError:
                os.link(source, private)
            # Nested launches find the source home through this record, as for upstream links.
            (target_dir / _SOURCE_RECORD).write_text(f"{source_dir.resolve()}\n", encoding="utf-8")
        except OSError:
            continue  # In use, or another volume: the upstream bridge handles this file.


def wrap_populate_codex_home_config(original: Callable[..., None]) -> Callable[..., None]:
    """Share logins without symlink rights before the bridge fills the private Codex home.

    Covers ``auth.json`` and Codex's encrypted MCP login store (see codex_windows_mcp_login).
    """

    @functools.wraps(original)
    def populate(target_dir: Path, source_dir: Path, *args: Any, **kwargs: Any) -> None:
        if IS_WINDOWS and kwargs.get("include_credentials", True) and Path(source_dir).is_dir():
            Path(target_dir).mkdir(parents=True, exist_ok=True)
            sync_private_credentials(Path(target_dir), Path(source_dir))
            from omnigent.inner.codex_windows_mcp_login import share_mcp_login_store

            share_mcp_login_store(Path(target_dir), Path(source_dir))
        original(target_dir, source_dir, *args, **kwargs)

    return populate


# Codex's sandbox gives each new session write access to the whole temp folder before its first
# command, and Windows copies that right to every file there: minutes for a large one.
_TEMP_VARS = ("TEMP", "TMP", "TMPDIR")
_temp_pins: dict[Path, int] = {}
_HOLD_PREFIX = ".in-use"


def session_temp_folder(codex_home: Path) -> Path:
    """The temp folder of the session that owns *codex_home*: beside it, never inside."""
    return codex_home.with_name(f"{codex_home.name}-tmp")


def use_session_temp(env: MutableMapping[str, str], codex_home: Path) -> None:
    """Name the session's own temp folder in *env*, and hold a file open in it.

    Commands can write in the folder. An emptied folder can be turned into a link, and Codex's
    sandbox then opens the link's target to the next command, ``CODEX_HOME`` included. Windows
    neither removes nor renames an open file, so the folder stays a folder.
    """
    folder = session_temp_folder(codex_home)
    if folder not in _temp_pins:  # letting go, even for a moment, would allow the swap
        _temp_pins[folder] = _hold_temp_folder(folder)
    env.update(dict.fromkeys(_TEMP_VARS, str(folder)))


def _hold_temp_folder(folder: Path) -> int:
    """Make *folder* and return a new file held open in it; refuse a link in its place."""
    from omnigent.errors import ErrorCode, OmnigentError
    from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl
    from omnigent.native.windows_bridge_cleanup import remove_tree
    from omnigent.windows_reparse import (
        FILE_READ_ATTRIBUTES,
        GENERIC_WRITE,
        LinkComponentError,
        hold_directories,
        open_beneath,
    )

    if folder.is_junction() or folder.is_symlink():
        remove_tree(folder)
    # Not mkdir(mode=0o700): Windows then grants "owner rights" only, which Codex's restricted
    # token cannot use. A kept folder also keeps Codex's grant, so a resume does not pay again.
    with contextlib.suppress(FileExistsError):
        _WindowsOwnerAcl().create_directory(folder)
    # A new name each time: nothing a command left behind can be in the way.
    name = f"{_HOLD_PREFIX}-{uuid.uuid4().hex}"
    try:
        # The file is created in the directory object that was checked, not by path, and the
        # open fails if that directory has become a link: a swap cannot move the file.
        with hold_directories(folder.parent, (folder.name,), follow_base=True) as directory:
            access = GENERIC_WRITE | FILE_READ_ATTRIBUTES
            held = open_beneath(directory, name, access, create_file=True)
    except (LinkComponentError, NotADirectoryError) as exc:
        raise OmnigentError(
            "Codex was not started; start the session again, because something replaced its "
            f"temporary folder {folder} with a link or a file.",
            code=ErrorCode.HARNESS_NOT_CONFIGURED,
        ) from exc
    for old in folder.glob(f"{_HOLD_PREFIX}*"):
        with contextlib.suppress(OSError):  # held, as ours is, or not a file
            old.unlink()
    return held


def release_session_temp(codex_home: Path) -> None:
    """Close the held file, so that the session's temp folder can be removed."""
    pin = _temp_pins.pop(session_temp_folder(codex_home), None)
    if pin is not None:
        os.close(pin)


def wrap_prepare_codex_worker(original: Callable[..., Any]) -> Callable[..., Any]:
    """Give a Codex SDK worker its session's temp folder."""

    @functools.wraps(original)
    def prepare_codex_worker(*args: Any, **kwargs: Any) -> Any:
        if IS_WINDOWS and (env := kwargs.get("worker_env")) is not None:
            use_session_temp(env, kwargs["codex_home"])
        return original(*args, **kwargs)

    return prepare_codex_worker


def wrap_cleanup_process_cwd(original: Callable[[Any], None]) -> Callable[[Any], None]:
    """Remove the session's temp folder and what the upstream delete leaves on Windows.

    It leaves read-only files, such as Git packs.
    """

    @functools.wraps(original)
    def cleanup(self: Any) -> None:
        home, identity = self._codex_home_dir, self._codex_home_identity
        original(self)
        if not IS_WINDOWS or home is None:
            return
        from omnigent.native.windows_bridge_cleanup import remove_tree

        release_session_temp(home)
        # A program that a command left running can hold files; the stale sweep retries.
        with contextlib.suppress(OSError):
            remove_tree(session_temp_folder(home))
        with contextlib.suppress(OSError):
            left = home.lstat()
            if (left.st_dev, left.st_ino) == identity:
                remove_tree(home)

    return cleanup
