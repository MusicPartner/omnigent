"""Read the person's Codex configuration as Codex does, or say which file nobody can read.

Windows PowerShell 5 and Notepad start a UTF-8 file with a byte order mark. Codex accepts it, but
the TOML parsers do not. Omnigent gets the person's Codex folder and files at a few places; each
of them now gives a path whose TOML text comes without the mark. The person's file stays as it is.

TOML is always UTF-8. Several of upstream's readers of the private copy name no encoding, so
Windows without UTF-8 mode read a letter such as "å" wrong, and the next start saved it so. They
get the same path.
"""

from __future__ import annotations

import functools
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent._fork.patches import Patch, register
from omnigent.errors import ErrorCode, OmnigentError

_MARK = "\ufeff"


class CodexConfigUnreadableError(OmnigentError, ValueError):
    """Codex cannot start with this configuration file; the text is shown to the person."""

    title = "Codex can't read its configuration file."

    def __init__(self, cause: str) -> None:
        """
        :param cause: The file and the place in it, never what stands there: it can be a secret.
        """
        # Everybody in a shared session reads this, and the home folder holds the account's name.
        shown = cause.replace(f"{Path.home()}{os.sep}", f"~{os.sep}")
        super().__init__(
            "Codex was not started, because it cannot read your configuration. Correct this, "
            f"then start the session again: {shown}",
            code=ErrorCode.HARNESS_NOT_CONFIGURED,  # the chat shows the text of this code as it is
        )


class _CodexPath(Path):
    """A path that keeps its kind for the files below it and reads TOML without the mark."""

    def read_text(self, encoding: str | None = None, *args: Any, **kwargs: Any) -> str:
        if self.suffix != ".toml":
            return super().read_text(encoding, *args, **kwargs)
        return super().read_text(*args, encoding="utf-8", **kwargs).removeprefix(_MARK)

    def read_bytes(self) -> bytes:
        content = super().read_bytes()
        return content.removeprefix(_MARK.encode()) if self.suffix == ".toml" else content

    def write_text(self, data: str, encoding: str | None = None, *args: Any, **kwargs: Any) -> int:
        # Upstream's minimal copy names no encoding, and TOML is always UTF-8.
        return super().write_text(
            data, "utf-8" if self.suffix == ".toml" else encoding, *args, **kwargs
        )


def _gives_a_path(original: Callable[..., Path], _module: Any) -> Callable[..., Path]:
    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> Path:
        return _CodexPath(original(*args, **kwargs))

    return wrapper


def _takes_a_path(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    @functools.wraps(original)
    def wrapper(path: Path, *args: Any, **kwargs: Any) -> Any:
        return original(_CodexPath(path), *args, **kwargs)

    return wrapper


def _name_the_file(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    @functools.wraps(original)
    def read_codex_mcp_servers(source_home: Path, *args: Any, **kwargs: Any) -> Any:
        try:
            return original(source_home, *args, **kwargs)
        except ValueError as error:  # upstream's texts name the file and the place only
            raise CodexConfigUnreadableError(str(error)) from None

    return read_codex_mcp_servers


def _require_readable(path: Path) -> None:
    import tomllib

    import tomlkit
    from tomlkit.exceptions import ParseError, TOMLKitError

    try:
        text = path.read_text(encoding="utf-8")
        try:
            tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            tomlkit.parse(text)  # like Codex, it accepts more, such as a trailing comma
    except ParseError as error:
        place = f"{type(error).__name__} at line {error.line}, column {error.col}"
        raise CodexConfigUnreadableError(f"{path} ({place})") from None
    except (TOMLKitError, UnicodeError) as error:
        raise CodexConfigUnreadableError(f"{path} ({type(error).__name__})") from None


def _copy_without_the_mark(original: Callable[..., None], _module: Any) -> Callable[..., None]:
    @functools.wraps(original)
    def _populate_codex_home_config(target_dir: Path, source_dir: Path, **options: Any) -> None:
        target, source = _CodexPath(target_dir), _CodexPath(source_dir)
        copy, person = target / "config.toml", source / "config.toml"
        # A copy of an earlier start is kept, and then the person's file is not read.
        if options.get("include_credentials", True) and not copy.exists() and person.is_file():
            _require_readable(person)
        original(target, source, **options)
        if target.resolve() == source.resolve() or not copy.is_file():
            return
        if Path(copy).read_bytes().startswith(_MARK.encode()):
            from omnigent.harnesses.codex_native.launch_args import _write_private_config

            _write_private_config(copy, copy.read_text())  # replaces a link, never its target

    return _populate_codex_home_config


_EXECUTOR = "omnigent.inner.codex_executor"
for _target, _attr, _factory, _fingerprint, _layer in (
    (_EXECUTOR, "_codex_home_config_source_from_env", _gives_a_path, "da631e39037f33f6", 0),
    (_EXECUTOR, "_populate_codex_home_config", _copy_without_the_mark, "e7a53200113d16a1", 2),
    (
        "omnigent.onboarding.codex_auth_readiness",
        "load_codex_config",
        _takes_a_path,
        "d3b04aa739ab7d65",
        0,
    ),
    (
        "omnigent.mcp_disabled_servers",
        "_read_codex_config",
        _takes_a_path,
        "b6ac00972c7e142b",
        0,
    ),
    ("omnigent.install_ledger", "_toml_has_table", _takes_a_path, "e1104970d1c3e6cd", 0),
):
    register(
        Patch(
            _target,
            _attr,
            _factory,
            _fingerprint,
            "accept the byte order mark in the person's Codex configuration, as Codex does",
            layer=_layer,
        )
    )
_SERVER, _BRIDGE = (f"omnigent.harnesses.codex_native.{name}" for name in ("app_server", "bridge"))
for _target, _attr, _fingerprint in (
    (_SERVER, "_materialize_codex_profile_for_start", "bb99214d5c124456"),
    (_SERVER, "_sync_codex_developer_instructions", "a76ec5b9009f3bb7"),
    (_BRIDGE, "read_codex_home_config_model", "6086395e7c1933a2"),
    (_BRIDGE, "read_codex_home_config_effort", "467e8bdbcc59ea67"),
    (_BRIDGE, "read_codex_config_developer_instructions_state_from_home", "3950deca1acd9f54"),
):
    register(
        Patch(
            _target,
            _attr,
            _takes_a_path,
            _fingerprint,
            "read the private Codex configuration as UTF-8, also without Python's UTF-8 mode",
        )
    )
register(
    Patch(
        "omnigent.harnesses.codex_native.launch_args",
        "read_codex_mcp_servers",
        _name_the_file,
        "67420048ed0caf43",
        "the chat names the Codex configuration file that cannot be read",
    )
)
