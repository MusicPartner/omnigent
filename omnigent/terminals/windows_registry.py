"""Route ``TerminalRegistry`` terminal creation through a pluggable mux backend."""

from __future__ import annotations

import contextvars
import functools
from collections.abc import Callable
from typing import Any

from omnigent._fork.repl_terminal_log import ModelAccessUnsupported
from omnigent.inner.terminal import TerminalCreateResult
from omnigent.terminals.backend import TerminalMuxBackend, default_terminal_mux_backend
from omnigent.terminals.psmux import PsmuxTerminalMuxBackend

_ACTIVE_BACKEND: contextvars.ContextVar[TerminalMuxBackend | None] = contextvars.ContextVar(
    "omnigent_terminal_mux_backend", default=None
)


def wrap_create_terminal_instance(
    upstream_create: Callable[..., TerminalCreateResult],
) -> Callable[..., TerminalCreateResult]:
    """Dispatch creation to the mux backend of the registry whose ``launch`` is running."""

    def create_terminal_instance(*args: Any, **kwargs: Any) -> TerminalCreateResult:  # type: ignore[explicit-any]
        backend = _ACTIVE_BACKEND.get()
        model_access = kwargs.get("model_access") is not None
        if model_access and isinstance(backend, PsmuxTerminalMuxBackend):
            # The upstream builder is tmux-only and needs a sandbox Windows terminals lack.
            raise ModelAccessUnsupported(
                "Claude model-access terminals need a sandbox, which Windows terminals "
                "do not support"
            )
        # Model-access launches need the upstream builder's extra parameter.
        if backend is None or model_access:
            return upstream_create(*args, **kwargs)
        kwargs.pop("model_access", None)
        if "parent_os_env_spec" in kwargs:
            kwargs["parent_os_env"] = kwargs.pop("parent_os_env_spec")
        instance, cwd = backend.create(*args, **kwargs)
        return TerminalCreateResult(instance=instance, cwd=cwd)

    return create_terminal_instance


def wrap_init(original_init: Callable[..., None]) -> Callable[..., None]:
    """Give the registry constructor a ``backend`` option."""

    @functools.wraps(original_init)
    def __init__(self: Any, *args: Any, backend: TerminalMuxBackend | None = None, **kwargs: Any):  # type: ignore[explicit-any]
        original_init(self, *args, **kwargs)
        self._backend = backend or default_terminal_mux_backend()

    return __init__


def wrap_launch(original_launch: Callable[..., Any]) -> Callable[..., Any]:
    """Scope the registry's mux backend to one ``launch`` call."""

    @functools.wraps(original_launch)
    async def launch(self: Any, *args: Any, **kwargs: Any) -> Any:  # type: ignore[explicit-any]
        token = _ACTIVE_BACKEND.set(self._backend)
        try:
            return await original_launch(self, *args, **kwargs)
        finally:
            _ACTIVE_BACKEND.reset(token)

    return launch
