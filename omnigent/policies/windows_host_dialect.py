"""Which shell dialect a session's built-in OS shell (``sys_os_shell``) runs.

Windows hosts run it in PowerShell (see ``omnigent.inner.windows_os_shell``) and a watch
(``sys_watch_set``) in cmd, which the PowerShell reading covers, but the
policy server cannot see a host's platform. The server records, per session, whether
the host advertised :data:`CAP_OS_SHELL_POWERSHELL` for a local OS environment; the
shell policies then analyse ``sys_os_shell`` text as PowerShell. A session with no
record (an older host, or a process that never built its policy engine) is analysed
as bash, and also as PowerShell when it uses PowerShell-only syntax (``& "git"``, a
backtick escape, ``| % { ... }``, ``$x = ...``); the stricter verdict wins. Only the
bash reading may ask about a part it cannot read, so a POSIX host is not asked about
PowerShell spellings.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from omnigent.runtime.tool_events import POWERSHELL_MARK

CAP_OS_SHELL_POWERSHELL = "fork_os_shell_powershell"
# Built-in tools whose command runs in the host's own shell, not in bash everywhere.
HOST_SHELL_TOOLS = frozenset({"sys_os_shell", "sys_watch_set", "mcp__omnigent__sys_watch_set"})
_MAX_SESSIONS = 4096
_sessions: dict[str, bool | Callable[[], bool]] = {}


def record(conversation_id: str, runs_powershell: bool | Callable[[], bool]) -> None:
    """Remember whether *conversation_id*'s built-in OS shell runs PowerShell.

    :param runs_powershell: The answer, or a function that finds it when a policy asks.
    """
    if len(_sessions) >= _MAX_SESSIONS:
        _sessions.clear()
    _sessions[conversation_id] = runs_powershell


def os_shell_dialect(event: Mapping[str, Any]) -> bool | None:  # type: ignore[explicit-any]
    """
    Whether the ``sys_os_shell`` call in *event* runs in PowerShell.

    :param event: Policy event whose ``context.conversation_id`` names the session.
    :returns: The server's record for the session; ``None`` when unrecorded.
    """
    context = event.get("context")
    conversation_id = context.get("conversation_id") if isinstance(context, Mapping) else None
    if not isinstance(conversation_id, str):
        return None
    recorded = _sessions.get(conversation_id)
    if not callable(recorded):
        return recorded
    answer = recorded()
    if _sessions.get(conversation_id) is recorded:  # no newer record since
        _sessions[conversation_id] = answer
    return answer


def marked_powershell(event: Mapping[str, Any]) -> bool:  # type: ignore[explicit-any]
    """Whether the harness says that this call runs in PowerShell (:data:`POWERSHELL_MARK`)."""
    data = event.get("data")
    return isinstance(data, Mapping) and data.get(POWERSHELL_MARK) is True


def os_shell_runs_powershell(event: Mapping[str, Any]) -> bool:  # type: ignore[explicit-any]
    """Whether the server's record or the harness says that ``sys_os_shell`` is PowerShell."""
    return marked_powershell(event) or os_shell_dialect(event) is True
