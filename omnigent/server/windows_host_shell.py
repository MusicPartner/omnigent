"""Record, per session, whether its host runs the built-in OS shell in PowerShell.

Also records the session's workspace for :mod:`omnigent.policies.session_workspace`.

Feeds :mod:`omnigent.policies.windows_host_dialect`: a session's ``sys_os_shell`` runs
PowerShell when its agent uses a local OS environment and the session's host advertised
``CAP_OS_SHELL_POWERSHELL``. A remote sandbox, an older host or an offline host keeps
the bash/cmd analysis.
"""

from __future__ import annotations

import functools
import logging
import weakref
from collections.abc import Callable
from typing import Any

from omnigent.policies import session_workspace, windows_host_dialect

_logger = logging.getLogger(__name__)
_LOCAL_OS_ENV = "caller_process"
_registry: weakref.ReferenceType[Any] | None = None  # type: ignore[explicit-any]


def wrap_registry_init(original: Callable[..., None]) -> Callable[..., None]:
    """Keep a reference to the server's live host registry."""

    @functools.wraps(original)
    def __init__(self: Any, *args: Any, **kwargs: Any) -> None:  # type: ignore[explicit-any]
        global _registry
        original(self, *args, **kwargs)
        _registry = weakref.ref(self)

    return __init__


def host_runs_powershell(host_id: str | None) -> bool:
    """Whether *host_id* is connected here and reported that it runs Windows with PowerShell."""
    registry = _registry() if _registry is not None else None
    connection = registry.get(host_id) if registry is not None and host_id else None
    return (
        connection is not None
        and windows_host_dialect.CAP_OS_SHELL_POWERSHELL in connection.hello.capabilities
    )


def _session_runs_powershell(  # type: ignore[explicit-any]
    kwargs: dict[str, Any],
) -> bool | Callable[[], bool]:
    spec = kwargs.get("spec")
    os_env = getattr(spec, "os_env", None)
    # Without an OS environment an ACP agent still runs its commands on the host.
    if os_env is not None and getattr(os_env, "type", None) != _LOCAL_OS_ENV:
        return False
    registry = _registry() if _registry is not None else None
    if registry is None:
        return False
    from omnigent.runner.routing import routing_host_id

    store = kwargs["conversation_store"]
    conversation = kwargs.get("conversation") or store.get_conversation(kwargs["conversation_id"])
    if conversation is None:
        return False

    def runs_powershell() -> bool:
        try:
            return host_runs_powershell(routing_host_id(conversation, store))
        except Exception:  # a lookup failure keeps the bash/cmd analysis
            _logger.warning("Could not tell the session's shell dialect", exc_info=True)
            return False

    # A sub-agent has no host of its own: finding it reads its ancestors, which only a
    # policy that judges a shell call needs.
    own_host = getattr(conversation, "host_id", "") is not None
    return runs_powershell() if own_host else runs_powershell


def _session_workspace(kwargs: dict[str, Any]) -> str | None:  # type: ignore[explicit-any]
    workspace = getattr(kwargs.get("conversation"), "workspace", None)
    return workspace if isinstance(workspace, str) else None


def wrap_build_policy_engine(original: Callable[..., Any]) -> Callable[..., Any]:  # type: ignore[explicit-any]
    """Record the session's shell dialect and workspace whenever its policy engine is built."""

    @functools.wraps(original)
    def build_policy_engine(**kwargs: Any) -> Any:  # type: ignore[explicit-any]
        if kwargs.get("conversation") is None:
            # One read feeds the builder and both lookups below.
            try:
                kwargs["conversation"] = kwargs["conversation_store"].get_conversation(
                    kwargs["conversation_id"]
                )
            except Exception:  # the builder reads (and fails) on its own
                _logger.warning("Could not read the session's conversation", exc_info=True)
        engine = original(**kwargs)
        try:
            runs_powershell = _session_runs_powershell(kwargs)
        except Exception:  # a lookup failure keeps the bash/cmd analysis
            _logger.warning("Could not tell the session's shell dialect", exc_info=True)
            runs_powershell = False
        windows_host_dialect.record(kwargs["conversation_id"], runs_powershell)
        try:
            workspace = _session_workspace(kwargs)
        except Exception:  # without a root, worktree_guard denies every absolute path
            _logger.warning("Could not read the session's workspace", exc_info=True)
            workspace = None
        session_workspace.record(kwargs["conversation_id"], workspace)
        return engine

    return build_policy_engine
