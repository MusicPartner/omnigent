"""Windows launcher flavours layered over the upstream sandbox exec launcher."""

from __future__ import annotations

import contextlib
import functools
import os
import sys
import tempfile
from collections.abc import Callable

_ENV_MARKER = "# omnigent-launcher-env-v1:"


def wrap_exec_launcher(create: Callable[..., str]) -> Callable[..., str]:
    """Return ``create`` with Windows ``.cmd`` or native launchers on ``nt``.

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
        native = os.environ.get("OMNIGENT_WINDOWS_EXEC_LAUNCHER") in {"native", "native-dev"}
        if native and snapshot:
            return path
        if native:
            from omnigent.inner import windows_exec_launcher

            with contextlib.suppress(OSError):
                os.unlink(path)
            sandbox = args[1] if len(args) > 1 else kwargs["sandbox"]
            active = bool(getattr(sandbox, "active", False))
            return windows_exec_launcher.create_native_exec_launcher(
                inline, interpreter, active=active
            )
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
