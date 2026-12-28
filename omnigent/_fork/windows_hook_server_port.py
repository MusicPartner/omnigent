"""The tool hooks of Claude Code and Codex send only to this account's own processes on Windows.

A hook sends the login to the server, and each tool call to the runner's relay; Codex's hook
first asks the process that started Codex. When one of them has stopped, another Windows
account can listen on its port, read what the hook sends and answer that a call may run. So
the hook looks at who listens after it connected and before it sends anything.

The relay and the process that started Codex always run as this account. A local server can
also be someone else's on purpose, such as one under a service account. The runner knows
which it is and notes the address of its own local server in the bridge folder, because the
record of a stopped server is gone.

When the owner cannot be verified, the hook acts as when nobody answers: it tries again and
then refuses the call. Nothing was sent, and a call that runs unjudged is worse than one that
waits.
"""

from __future__ import annotations

import functools
import inspect
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

from omnigent._fork.patches import Patch, register

_HOOKS = ("omnigent.harnesses.claude_native.", "omnigent.harnesses.codex_native.hook")
_LOCAL_SERVER_FILE = "local_server_url"
# The relay and the process that started Codex have no such path.
_SERVER_PATH = "/v1/"


def _note_local_server(bridge_dir: Path, server_url: str) -> None:
    """Tell the hooks of *bridge_dir* whether *server_url* is this account's local server."""
    from omnigent.runner.windows_server_port import checks_listener

    note = Path(bridge_dir) / _LOCAL_SERVER_FILE
    if checks_listener(server_url):
        note.write_text(server_url, encoding="utf-8")
    else:
        note.unlink(missing_ok=True)


def _with_note(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    signature = inspect.signature(original)

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        arguments = signature.bind(*args, **kwargs).arguments
        if sys.platform == "win32" and arguments.get("ap_server_url"):
            _note_local_server(arguments["bridge_dir"], arguments["ap_server_url"])
        return result

    return wrapper


def _bridge_dir() -> Path | None:
    """The folder of this hook's session, from its command line."""
    for option, value in zip(sys.argv, [*sys.argv[1:], ""], strict=True):
        name, _, joined = option.partition("=")
        if name == "--bridge-dir":
            return Path(joined or value)
    return None


def _is_own_server(url: Any, bridge_dir: Path | None) -> bool:
    from omnigent.host import local_server

    place = url.netloc.decode()
    address = f"{url.scheme}://{place}"
    try:
        noted = (bridge_dir / _LOCAL_SERVER_FILE).read_text("utf-8") if bridge_dir else ""
    except OSError:
        noted = ""
    if urlsplit(noted).netloc != place and not local_server.local_url_is_recorded_server(address):
        return True
    return not local_server.local_url_has_foreign_listener(address)


def _is_own_process(url: Any, bridge_dir: Path | None) -> bool:
    """Whether this account runs what listens at *url*; the relay's record names the runner."""
    import psutil

    from omnigent.host import windows_local_server

    record = (bridge_dir or Path()) / "tool_relay.json"
    try:
        pid = json.loads(record.read_text("utf-8")).get("pid")
    except (OSError, ValueError):
        pid = None
    runner = SimpleNamespace(psutil=psutil, _LOCAL_SERVER_PID_PATH=record)
    try:
        listeners = windows_local_server._loopback_listeners(psutil, url.port, url.host)
    except (psutil.Error, OSError):
        return False
    return bool(listeners) and (
        windows_local_server._listeners_are_ours(runner, pid, listeners) is True
    )


def _refusal(url: Any) -> str | None:
    # The user's way out, as in `local_server`, which is slow to import for a call to the relay.
    if os.environ.get("OMNIGENT_LOCAL_SERVER_REUSE_OWNER_CHECK", "1").strip() == "0":
        return None
    is_own = _is_own_server if _SERVER_PATH in url.path else _is_own_process
    if is_own(url, _bridge_dir()):
        return None
    return f"the listener on port {url.port} is not verifiably this user's Omnigent"


def _check_connections(httpx: Any, is_loopback_url: Callable[[str], bool]) -> None:
    """Make every client of this hook process look at who it connected to."""
    connected = "connection.connect_tcp.complete"

    class Client(httpx.Client):  # type: ignore[misc]
        def send(self, request: Any, **options: Any) -> Any:
            def look(event: str, info: Any) -> None:
                if event == connected and (refusal := _refusal(request.url)):
                    info["return_value"].close()
                    raise httpx.ConnectError(refusal)

            if is_loopback_url(str(request.url)):
                request.extensions["trace"] = look
            return super().send(request, **options)

    class AsyncClient(httpx.AsyncClient):  # type: ignore[misc]
        async def send(self, request: Any, **options: Any) -> Any:
            async def look(event: str, info: Any) -> None:
                if event == connected and (refusal := _refusal(request.url)):
                    await info["return_value"].aclose()
                    raise httpx.ConnectError(refusal)

            if is_loopback_url(str(request.url)):
                request.extensions["trace"] = look
            return await super().send(request, **options)

    httpx.Client, httpx.AsyncClient = Client, AsyncClient


def _in_hook_process(httpx: Any, module: Any) -> Any:
    """Change httpx itself: Claude's hook imports it again, after this module."""
    spec = getattr(sys.modules["__main__"], "__spec__", None)
    if sys.platform == "win32" and spec and spec.name.startswith(_HOOKS):
        _check_connections(httpx, module.is_loopback_url)
    return httpx


register(
    Patch(
        "omnigent.native.native_policy_hook",
        "httpx",
        _in_hook_process,
        None,
        "a hook on Windows looks at who listens before it sends the login or a call",
    )
)
for _module_name, _attr, _fingerprint in (
    ("omnigent.harnesses.claude_native.bridge", "build_hook_settings", "75612cedd90f3f40"),
    ("omnigent.harnesses.codex_native.bridge", "write_policy_hook_config", "65202f2fc93065cd"),
):
    register(
        Patch(
            _module_name,
            _attr,
            _with_note,
            _fingerprint,
            "tell the hooks on Windows which server is this account's own local one",
            layer=1,
        )
    )
