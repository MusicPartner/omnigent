"""Native Copilot terminal on Windows: private bridge folder, targeted paste, UTF-8 pane, CLI."""

from __future__ import annotations

import contextlib
import functools
import shutil
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent._fork.patches import Patch, passthrough, register, replaces_upstream

_BRIDGE = "omnigent.harnesses.copilot_native.bridge"


def former_root() -> Path | None:
    """Where the bridge folders were before, in the temp folder; ``None`` where they still are."""
    from omnigent._platform import stable_user_id

    if sys.platform != "win32":
        return None
    return Path(tempfile.gettempdir()) / f"omnigent-{stable_user_id()}" / "copilot-native"


def former_folder(bridge_dir: Path) -> Path | None:
    """The folder that an older version gave the session of *bridge_dir*."""
    root = former_root()
    return root / bridge_dir.name if root else None


def leave_former_folder(bridge_dir: Path) -> None:
    """Take the mirror's position out of the session's former folder and remove that folder.

    It holds logins of a relay that is gone; the new folder gets its own.
    """
    from omnigent.harnesses.copilot_native import bridge
    from omnigent.harnesses.copilot_native.forwarder import _STATE_FILE
    from omnigent.native.windows_bridge_cleanup import remove_tree

    former = former_folder(bridge_dir)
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


def _make_private(folder: Path, remove: Callable[[Path], None] = shutil.rmtree) -> None:
    """Create *folder* for this user only; *remove* it first when others could write to it."""
    from omnigent.inner import windows_private_path
    from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl
    from omnigent.windows_reparse import is_link_or_reparse

    acl = _WindowsOwnerAcl()
    try:
        with contextlib.suppress(FileExistsError):
            acl.create_directory(folder)
            return
        if owner_only(folder):
            return
        if is_link_or_reparse(folder) or not windows_private_path.owned_by_this_user(folder):
            raise PermissionError(f"{folder} belongs to someone else")
        # Nothing in an open folder can be trusted: a planted relay token would be kept.
        remove(folder)
        acl.create_directory(folder)
    except OSError as exc:
        raise RuntimeError(
            f"copilot-native bridge path {folder} is not owner-only: others may have written "
            "to it. Stop the GitHub Copilot sessions, delete it and start again."
        ) from exc


def _remove_unused(root: Path) -> None:
    """Remove *root* and its empty folders; raise at the first folder that holds anything."""
    for session in root.iterdir():
        session.rmdir()
    root.rmdir()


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
        # It holds the folders of running sessions.
        _make_private(folder, _remove_unused)
        for name in path.relative_to(folder).parts:
            folder = folder / name
            _make_private(folder)

    return ensure_dir


def owner_only(path: Path) -> bool:
    """Return whether *path* is a real folder whose ACL grants only this user."""
    from omnigent.harnesses.claude_native import windows_diagnostics

    try:
        windows_diagnostics.open_directory(path)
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
    if sys.platform != "win32":
        return passthrough(original)

    def which(command: str) -> str | None:
        from omnigent.onboarding.fork_copilot_install import copilot_cli_path

        if command == module._DEFAULT_COPILOT_COMMAND:
            return copilot_cli_path()
        return shutil.which(command)

    @functools.wraps(original)
    def resolve(*, env: Any = None, which: Any = which) -> str:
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
