"""Route ``TerminalRegistry`` terminal creation through a pluggable mux backend."""

from __future__ import annotations

import contextvars
import functools
import sys
from collections.abc import Callable
from typing import Any

from omnigent.inner.terminal import TerminalCreateResult
from omnigent.terminals.backend import TerminalMuxBackend, default_terminal_mux_backend

_ACTIVE_BACKEND: contextvars.ContextVar[TerminalMuxBackend | None] = contextvars.ContextVar(
    "omnigent_terminal_mux_backend", default=None
)


def install(cls: Any) -> Any:  # type: ignore[explicit-any]  # decorates the registry class
    """Give ``cls`` a ``backend`` option and route its terminal creation through it.

    Rebinds the registry module's ``create_terminal_instance`` to a dispatcher that
    uses the backend of the registry whose ``launch`` is running.
    """
    module: Any = sys.modules[cls.__module__]  # type: ignore[explicit-any]  # seam rule 7
    upstream_create: Callable[..., TerminalCreateResult] = module.create_terminal_instance

    def create_terminal_instance(*args: Any, **kwargs: Any) -> TerminalCreateResult:  # type: ignore[explicit-any]
        backend = _ACTIVE_BACKEND.get()
        # Model-access launches need the upstream builder's extra parameter.
        if backend is None or kwargs.get("model_access") is not None:
            return upstream_create(*args, **kwargs)
        kwargs.pop("model_access", None)
        if "parent_os_env_spec" in kwargs:
            kwargs["parent_os_env"] = kwargs.pop("parent_os_env_spec")
        instance, cwd = backend.create(*args, **kwargs)
        return TerminalCreateResult(instance=instance, cwd=cwd)

    module.create_terminal_instance = create_terminal_instance

    original_init = cls.__init__

    @functools.wraps(original_init)
    def __init__(self: Any, *args: Any, backend: TerminalMuxBackend | None = None, **kwargs: Any):  # type: ignore[explicit-any]
        original_init(self, *args, **kwargs)
        self._backend = backend or default_terminal_mux_backend()

    original_launch = cls.launch

    @functools.wraps(original_launch)
    async def launch(self: Any, *args: Any, **kwargs: Any) -> Any:  # type: ignore[explicit-any]
        token = _ACTIVE_BACKEND.set(self._backend)
        try:
            return await original_launch(self, *args, **kwargs)
        finally:
            _ACTIVE_BACKEND.reset(token)

    cls.__init__ = __init__
    cls.launch = launch
    return cls
