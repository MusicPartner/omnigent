"""Re-quote upstream shell command text for the Windows shell consumer."""

from __future__ import annotations

import functools
import shlex
from collections.abc import Callable
from typing import Any

from omnigent.native import shell as native_shell


def requote_shell_text(
    original: Callable[[Any], str | None],
) -> Callable[[Any], str | None]:
    """Wrap a getter that returns ``shlex.join`` text so Windows gets native quoting.

    ``shlex.split`` reverses ``shlex.join`` exactly, so the argv is recovered and
    formatted again with :func:`omnigent.native.shell.shell_join`. Off Windows the
    upstream text is returned unchanged.
    """

    @functools.wraps(original)
    def getter(self: Any) -> str | None:
        text = original(self)
        if text is None or not native_shell.IS_WINDOWS:
            return text
        return native_shell.shell_join(shlex.split(text))

    return getter
