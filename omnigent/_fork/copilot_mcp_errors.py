"""The errors of a session's MCP servers are shown without what an address keeps secret.

A harness quotes the address that failed, which can hold a password or a key, and every reader
of the session sees the ``/mcp`` panel and the banner of a start.
"""

from __future__ import annotations

import dataclasses
import functools
import re
from collections.abc import Callable
from typing import Any

from omnigent._fork.patches import Patch, register

_SCAFFOLD = "omnigent.runtime.harnesses._scaffold"
# To the next white space, because a password can hold a quotation mark.
_AFTER_SCHEME = re.compile(r"(?<=://)\S+")


def _cleaned(match: re.Match[str]) -> str:
    from omnigent.diagnostics import redact_url

    # Text without white space, such as JSON, can hold several addresses.
    shown = re.split(r"[?#]", match[0], maxsplit=1)[0]
    return "://".join(redact_url(part) or "" for part in shown.split("://"))


def without_secrets(text: str) -> str:
    """*text* with each address cleaned as ``redact_url`` does it."""
    return _AFTER_SCHEME.sub(_cleaned, text)


def _clean_body(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    @functools.wraps(original)
    def live_mcp_body(statuses: list[Any] | None) -> dict[str, Any]:
        return original(
            statuses
            and [
                dataclasses.replace(each, error=without_secrets(each.error))
                if each.error
                else each
                for each in statuses
            ]
        )

    return live_mcp_body


def _clean_detail(original: Callable[..., str], _module: Any) -> Callable[..., str]:
    @functools.wraps(original)
    def live_mcp_detail(exc: BaseException) -> str:
        # Before it is cut, which can leave a password without its "@".
        return original(Exception(without_secrets(str(exc))))

    return live_mcp_detail


register(
    Patch(
        _SCAFFOLD,
        "_live_mcp_body",
        _clean_body,
        "458065053048f9f7",
        "`/mcp` shows a server's error without the password or key of an address",
    )
)
register(
    Patch(
        _SCAFFOLD,
        "_live_mcp_detail",
        _clean_detail,
        "af0536375e3ff0e3",
        "`/mcp` shows why a reconnect failed without the password or key of an address",
    )
)
