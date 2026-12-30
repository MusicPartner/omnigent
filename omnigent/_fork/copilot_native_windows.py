"""Native Copilot terminal on Windows: private bridge folder, targeted paste, UTF-8 pane, CLI."""

from __future__ import annotations

import contextlib
import functools
import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent._fork.patches import Patch, passthrough, register, replaces_upstream

_BRIDGE = "omnigent.harnesses.copilot_native.bridge"


def leave_former_folder(bridge_dir: Path) -> None:
    """Take the mirror's position out of the session's former folder and remove that folder.

    It holds logins of a relay that is gone; the new folder gets its own.
    """
    from omnigent.harnesses.copilot_native import bridge
    from omnigent.harnesses.copilot_native.forwarder import _STATE_FILE
    from omnigent.native.windows_bridge_cleanup import former_copilot_folder, remove_tree

    former = former_copilot_folder(bridge_dir)
    # A folder that others could write to is not read, and not ours to remove here.
    if former is None or not owner_only(former):
        return
    state = former / _STATE_FILE
    if state.is_file() and not (bridge_dir / _STATE_FILE).exists():
        bridge.prepare_bridge_files(bridge_dir)
        shutil.copyfile(state, bridge_dir / _STATE_FILE)
    # The sweep of the host finishes what a held file stops.
    with contextlib.suppress(OSError):
        remove_tree(former)


def _root_in_the_data_folder(original: Path, module: Any) -> Path:  # noqa: ARG001
    if sys.platform != "win32":
        return original
    from omnigent.native.native_bridge_common import native_bridge_data_dir

    return native_bridge_data_dir() / "copilot-native"


def _relay_with_the_data_folder(original: Callable[..., Any], module: Any) -> Any:  # noqa: ARG001
    """The relay accepts only a folder below the root, which it works out for itself."""
    if sys.platform != "win32":
        return passthrough(original)

    @functools.wraps(original)
    def build(*args: Any, **options: Any) -> Any:
        from omnigent.native.native_bridge_common import native_bridge_data_dir
        from omnigent.process_logging import DATA_DIR_ENV_VAR

        entry = original(*args, **options)
        entry["env"][DATA_DIR_ENV_VAR] = str(native_bridge_data_dir())
        return entry

    return build


def _make_private(
    folder: Path, *, holds_sessions: bool = False, session: Path | None = None
) -> None:
    """Create *folder* for this user only, or close the one that is there as Claude Code does.

    :param session: The session's folder, when *folder* is one in it.
    """
    from omnigent.inner import windows_private_path
    from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl
    from omnigent.windows_reparse import is_link_or_reparse

    try:
        with contextlib.suppress(FileExistsError):
            _WindowsOwnerAcl().create_directory(folder)
            return
        if not (
            holds_sessions
            or owner_only(folder)
            or is_link_or_reparse(folder)
            or not windows_private_path.owned_by_this_user(folder)
        ):
            # Closed, but not verified: when this fails, the next start tries again.
            windows_private_path.protect_private_path(
                folder, directory=True, finished=False, pass_on=False
            )
            _move_links_out(folder, session or folder)
            _forget_the_position(folder)
        windows_private_path.keep_directory_private(
            folder, content=not holds_sessions, setting="OMNIGENT_DATA_DIR"
        )
    except OSError as exc:
        raise RuntimeError(
            f"Other accounts could have written to {folder}, so GitHub Copilot was not started. "
            "Stop its sessions, delete the folder and start again."
        ) from exc


def _move_links_out(folder: Path, session: Path) -> None:
    """Close all below the closed *folder*, and free the name of each link and second file name.

    Upstream writes through fixed names there and would write to what another account can read.
    """
    from omnigent._fork.copilot_native_hooks import move_aside
    from omnigent.inner.windows_private_path import protect_private_path
    from omnigent.windows_reparse import is_link_or_reparse

    def leads_out(entry: Path) -> bool:
        return is_link_or_reparse(entry) or (not entry.is_dir() and entry.lstat().st_nlink > 1)

    for entry in list(folder.iterdir()):
        try:
            if not leads_out(entry):
                protect_private_path(entry, directory=entry.is_dir())
            # Until it was closed, another account could still make it one.
            if leads_out(entry):
                move_aside(entry, session)
            elif entry.is_dir():
                _move_links_out(entry, session)
        except OSError:
            # A running session removes files too.
            if os.path.lexists(entry):
                raise


def _forget_the_position(bridge_dir: Path) -> None:
    """Remove what the chat has of the recording: the mirror works it out from the recording."""
    from omnigent.harnesses.copilot_native.forwarder import _STATE_FILE

    (bridge_dir / _STATE_FILE).unlink(missing_ok=True)
    if (bridge_dir / "subagents").is_dir():
        shutil.rmtree(bridge_dir / "subagents")
    # Upstream writes into a file of this name when one is there; who has it open could go on.
    for left in list(bridge_dir.glob("*.tmp")):
        left.unlink()


@replaces_upstream
def _private_folder(original: Callable[..., Any], module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)

    @functools.wraps(original)
    def ensure_dir(path: Path) -> None:
        from omnigent.harnesses.claude_native import bridge as claude_bridge

        folder = module._BRIDGE_ROOT
        # The data folder, which other harnesses keep their folders in too.
        claude_bridge._ensure_private_dir(folder.parent, None)
        _make_private(folder, holds_sessions=True)
        session = None
        for name in path.relative_to(folder).parts:
            folder = folder / name
            session = session or folder
            _make_private(folder, session=session)

    return ensure_dir


def owner_only(path: Path) -> bool:
    """Return whether *path* is a real folder whose ACL grants only this user."""
    from omnigent.inner.windows_private_path import open_directory

    try:
        open_directory(path)
    except OSError:
        return False
    return True


@replaces_upstream
def _owner_only_check(original: Callable[..., Any], module: Any) -> Any:  # noqa: ARG001
    if sys.platform != "win32":
        return passthrough(original)
    return functools.wraps(original)(lambda path: owner_only(path))


def _targeted_paste(original: Callable[..., Any], module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)

    @functools.wraps(original)
    def run_tmux(socket_path: str, *args: str) -> None:
        if args[0] == "load-buffer":
            from omnigent.native.mux import terminal_mux_load_buffer_args

            _command, _flag, buffer_name, paste_path = args
            # The paste file lies in the bridge folder, beside the terminal's target.
            info = module.read_tmux_info(Path(paste_path).parent)
            if info is None:
                raise RuntimeError("copilot-native tmux target not advertised")
            args = terminal_mux_load_buffer_args(
                buffer_name, paste_path, info["tmux_target"], windows=True
            )
        original(socket_path, *args)

    return run_tmux


def _utf8_pane(original: Any, module: Any) -> Any:  # noqa: ARG001
    if sys.platform != "win32":
        return original
    from omnigent.native.windows_mux_shim import _ModuleProxy

    return _ModuleProxy(
        original, {"run": functools.partial(original.run, encoding="utf-8", errors="replace")}
    )


def _installed_cli(original: Callable[..., Any], module: Any) -> Any:
    def which(command: str) -> str | None:
        from omnigent.onboarding.fork_copilot_install import copilot_cli_path

        if command == module._DEFAULT_COPILOT_COMMAND:
            return copilot_cli_path()
        return shutil.which(command)

    @functools.wraps(original)
    def resolve(*, env: Any = None, which: Any = which) -> str:
        from omnigent.onboarding.fork_copilot_install import configured_terminal_program

        if env is None and (command := configured_terminal_program()):
            env = {module._COPILOT_PATH_ENV: command}
        return original(env=env, which=which)

    return resolve


register(
    Patch(
        _BRIDGE,
        "_BRIDGE_ROOT",
        _root_in_the_data_folder,
        None,
        "keep the logins of the policy check and the relay out of the temp folder",
    )
)
register(
    Patch(
        _BRIDGE,
        "build_mcp_server_entry",
        _relay_with_the_data_folder,
        "d861458c47582f3f",
        "tell the MCP relay the data folder, which its bridge folder must be in",
        layer=1,
    )
)
register(
    Patch(
        _BRIDGE,
        "_ensure_dir",
        _private_folder,
        "02890ed85a00a29b",
        "make the folder of the relay token private with an ACL; chmod does nothing on Windows",
    )
)
register(
    Patch(
        _BRIDGE,
        "_is_owner_only",
        _owner_only_check,
        "ffd1458e6a5386e4",
        "check the ACL of the bridge folder; Windows reports mode 0777 for every folder",
    )
)
register(
    Patch(
        _BRIDGE,
        "_run_tmux",
        _targeted_paste,
        "9b1022602ba0227f",
        "load a paste into the receiving session; psmux buffers belong to a session",
    )
)
register(
    Patch(
        _BRIDGE,
        "subprocess",
        _utf8_pane,
        None,
        "read the pane as UTF-8, not in the Windows code page",
        layer=1,
    )
)
register(
    Patch(
        "omnigent.harnesses.copilot_native.main",
        "resolve_copilot_executable",
        _installed_cli,
        "1091d951539d00a1",
        "start the installed Copilot CLI, not VS Code's launcher of the same name",
    )
)
