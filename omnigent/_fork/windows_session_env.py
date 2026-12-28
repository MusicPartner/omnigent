"""``OMNIGENT_SESSION_ENV_PASSTHROUGH`` on Windows: an owner-only ACL protects the hand-over.

Upstream checks the hand-over file's POSIX owner and mode, and refuses on Windows. There the
folder's ACL grants only this user, and each file in it inherits that.
"""

from __future__ import annotations

import contextlib
import functools
import os
import stat
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from omnigent._fork.patches import Patch, passthrough, register, replaces_upstream

_SESSION_ENV = "omnigent.host.session_env"


def _requested(original: Callable[..., dict[str, str]], module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)

    @functools.wraps(original)
    def requested_session_env(source: Mapping[str, str] | None = None) -> dict[str, str]:
        env = os.environ if source is None else source
        listed = env.get(module.SESSION_ENV_PASSTHROUGH_ENV_VAR, "")
        # Without the values it only checks the names: values are what it refuses here.
        original({module.SESSION_ENV_PASSTHROUGH_ENV_VAR: listed})
        names = (name.strip() for name in listed.split(","))
        return {name: env[name] for name in names if name and name in env}

    return requested_session_env


def _folder_problem(original: Callable[[Path], str | None], module: Any) -> Any:  # noqa: ARG001
    if sys.platform != "win32":
        return passthrough(original)

    @functools.wraps(original)
    def problem(directory: Path) -> str | None:
        from omnigent.harnesses.claude_native.windows_diagnostics import open_directory

        found = original(directory)
        if found is None and os.path.lexists(directory):
            try:
                open_directory(directory)
            except OSError:
                return "accessible by other users"
        return found

    return problem


def _make_folder_private(original: Callable[[Path], None], module: Any) -> Any:  # noqa: ARG001
    if sys.platform != "win32":
        return passthrough(original)

    @functools.wraps(original)
    def make_private(directory: Path) -> None:
        from omnigent.inner import windows_private_path
        from omnigent.windows_reparse import is_link_or_reparse

        # The original names what is still wrong with the folder, and refuses it.
        with contextlib.suppress(OSError):
            if not is_link_or_reparse(directory) and windows_private_path.owned_by_this_user(
                directory
            ):
                windows_private_path.protect_private_path(directory, directory=True)
        original(directory)

    return make_private


@replaces_upstream
def _file_problem(original: Callable[[os.stat_result], str | None], module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)

    @functools.wraps(original)
    def problem(info: os.stat_result) -> str | None:
        if not stat.S_ISREG(info.st_mode):
            return "not a regular file"
        if time.time() - info.st_mtime > module._HANDOFF_MAX_AGE_S:
            return "stale"
        return None

    return problem


for _attr, _factory, _fingerprint, _reason in (
    (
        "requested_session_env",
        _requested,
        "1b9d43a1f2fdc017",
        "accept values to forward on Windows",
    ),
    (
        "_handoff_dir_problem",
        _folder_problem,
        "325a835111b318a2",
        "trust the hand-over folder only when its ACL grants this user alone",
    ),
    (
        "_make_handoff_dir_private",
        _make_folder_private,
        "9c91536bdce25120",
        "give the hand-over folder an owner-only ACL",
    ),
    (
        "_handoff_problem",
        _file_problem,
        "5ec6533ff876264b",
        "a hand-over file has the ACL of its folder, which was checked just before",
    ),
):
    register(Patch(_SESSION_ENV, _attr, _factory, _fingerprint, _reason))
