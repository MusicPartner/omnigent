"""Windows launcher flavours layered over the upstream sandbox exec launcher."""

from __future__ import annotations

import contextlib
import functools
import os
import sys
import tempfile
from collections.abc import Callable

_ENV_MARKER = "# omnigent-launcher-env-v1:"
# Unset and ``auto`` both mean the native launcher; ``cmd`` is an explicit opt-in.
_SELECTORS = frozenset({"", "auto", "native", "native-dev", "cmd"})
_CMD_REFUSED = (
    "Windows launcher: the native exec launcher is unavailable and the .cmd launcher "
    "forwards arguments through cmd.exe, which would interpret metacharacters. Set "
    "OMNIGENT_WINDOWS_EXEC_LAUNCHER=cmd only if every forwarded argument is trusted"
)


def wrap_exec_launcher(create: Callable[..., str]) -> Callable[..., str]:
    """Return ``create`` with Windows native (default) or ``.cmd`` launchers on ``nt``.

    The ``.cmd`` flavour needs ``OMNIGENT_WINDOWS_EXEC_LAUNCHER=cmd``; an
    unavailable native launcher fails closed instead of falling back to it.

    The upstream function still validates the policy and renders the launcher
    source; the result is re-emitted in a form ``CreateProcess`` can run.
    """

    @functools.wraps(create)
    def wrapper(*args: object, **kwargs: object) -> str:
        path = create(*args, **kwargs)
        if os.name != "nt":
            return path
        with open(path, encoding="utf-8") as fh:
            _shebang, _, body = fh.read().partition("\n")
        inline, _, snapshot = body.rstrip("\n").partition("\n")
        interpreter = sys.executable
        if "\n" in snapshot or not inline or not interpreter:
            return path
        # An environment snapshot is read back from the launcher file itself.
        if snapshot and not snapshot.startswith(_ENV_MARKER):
            return path
        selector = os.environ.get("OMNIGENT_WINDOWS_EXEC_LAUNCHER", "")
        if selector not in _SELECTORS:
            raise OSError(f"Windows launcher: unknown OMNIGENT_WINDOWS_EXEC_LAUNCHER {selector!r}")
        native = selector != "cmd"
        if native and snapshot:
            # The native launcher cannot carry an environment snapshot yet; the
            # ``.cmd`` flavour must be chosen explicitly for that case.
            with contextlib.suppress(OSError):
                os.unlink(path)
            raise OSError(_CMD_REFUSED)
        if native:
            from omnigent.inner import windows_exec_launcher

            with contextlib.suppress(OSError):
                os.unlink(path)
            sandbox = args[1] if len(args) > 1 else kwargs["sandbox"]
            active = bool(getattr(sandbox, "active", False))
            try:
                return windows_exec_launcher.create_native_exec_launcher(
                    inline, interpreter, active=active
                )
            except OSError as error:
                # Never fall back to ``.cmd``: cmd.exe would interpret
                # metacharacters in forwarded arguments (``&``, ``|``, ``>``).
                raise OSError(f"{_CMD_REFUSED} ({error})") from error
        fd, cmd_path = tempfile.mkstemp(prefix="omnigent-sandbox-", suffix=".cmd")
        if snapshot:
            inline = inline.replace(repr(path), repr(cmd_path))
        # A bare ``%`` in a batch file expands as a variable even inside quotes.
        escaped_inline = inline.replace("%", "%%")
        # cmd.exe reads the file in the OEM code page; UTF-8 keeps non-ASCII paths intact.
        script = f'@echo off\r\nchcp 65001 >nul\r\n"{interpreter}" -I -c "{escaped_inline}" %*\r\n'
        if snapshot:
            # The snapshot line is data for the launcher and never executed.
            script += f"exit /b %ERRORLEVEL%\r\n{snapshot}\r\n"
        with contextlib.suppress(OSError):
            os.unlink(path)
        # ``newline=""`` keeps the embedded CRLF from becoming CR CR LF.
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(script)
        os.chmod(cmd_path, 0o700)
        return cmd_path

    return wrapper
