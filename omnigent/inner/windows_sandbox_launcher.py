"""Windows launcher flavours layered over the upstream sandbox exec launcher."""

from __future__ import annotations

import contextlib
import functools
import os
import sys
import tempfile
from collections.abc import Callable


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
        inline = body.rstrip("\n")
        interpreter = sys.executable
        if "\n" in inline or not inline or not interpreter:
            return path
        with contextlib.suppress(OSError):
            os.unlink(path)
        if os.environ.get("OMNIGENT_WINDOWS_EXEC_LAUNCHER") in {"native", "native-dev"}:
            from omnigent.inner import windows_exec_launcher

            sandbox = args[1] if len(args) > 1 else kwargs["sandbox"]
            active = bool(getattr(sandbox, "active", False))
            return windows_exec_launcher.create_native_exec_launcher(
                inline, interpreter, active=active
            )
        # A bare ``%`` in a batch file expands as a variable even inside quotes.
        escaped_inline = inline.replace("%", "%%")
        script = f'@echo off\r\n"{interpreter}" -c "{escaped_inline}" %*\r\n'
        fd, cmd_path = tempfile.mkstemp(prefix="omnigent-sandbox-", suffix=".cmd")
        # ``newline=""`` keeps the embedded CRLF from becoming CR CR LF.
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(script)
        os.chmod(cmd_path, 0o700)
        return cmd_path

    return wrapper
