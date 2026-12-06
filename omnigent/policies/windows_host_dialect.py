"""Which shell dialect a session's built-in OS shell (``sys_os_shell``) runs.

Windows hosts run it in PowerShell (see ``omnigent.inner.windows_os_shell``), but the
policy server cannot see a host's platform. The server records, per session, whether
the host advertised :data:`CAP_OS_SHELL_POWERSHELL` for a local OS environment; the
shell policies then analyse ``sys_os_shell`` text as PowerShell. Unknown sessions keep
the bash/cmd analysis: it never allows what PowerShell analysis would deny, and a
command it cannot read asks, which a runner escalates to the server.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

CAP_OS_SHELL_POWERSHELL = "fork_os_shell_powershell"
OS_SHELL_TOOL = "sys_os_shell"
_MAX_SESSIONS = 4096
_sessions: dict[str, bool] = {}


def record(conversation_id: str, runs_powershell: bool) -> None:
    """Remember whether *conversation_id*'s built-in OS shell runs PowerShell."""
    if len(_sessions) >= _MAX_SESSIONS:
        _sessions.clear()
    _sessions[conversation_id] = runs_powershell


def os_shell_runs_powershell(event: Mapping[str, Any]) -> bool:  # type: ignore[explicit-any]
    """
    Whether the ``sys_os_shell`` call in *event* runs in PowerShell.

    :param event: Policy event whose ``context.conversation_id`` names the session.
    :returns: The server's record for the session; ``False`` when unrecorded.
    """
    context = event.get("context")
    conversation_id = context.get("conversation_id") if isinstance(context, Mapping) else None
    return isinstance(conversation_id, str) and _sessions.get(conversation_id, False)
