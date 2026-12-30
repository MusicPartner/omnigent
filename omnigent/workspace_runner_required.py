"""Answer ``runner_required`` (503) when a host workspace read needs the session's runner.

``RunnerRequired`` is a ``GitStatusUnavailable``, so the upstream reader reports it as a
500 ``git_status_failed``. The wrapper re-raises that failure as the 503 the UI treats
as "the runner is asleep".
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from types import ModuleType
from typing import Any

from omnigent.runtime.filesystem_registry import GitStatusUnavailable


class RunnerRequired(GitStatusUnavailable):
    """Repository git runs only in the session's OS environment, which is not connected."""


def wrap_runner_required(original: Callable[..., Any], module: ModuleType) -> Callable[..., Any]:
    """Return *original* with a runner-required git failure raised as a 503."""

    @functools.wraps(original)
    def read(*args: Any, **kwargs: Any) -> Any:
        try:
            return original(*args, **kwargs)
        except module.WorkspaceReaderError as exc:
            cause = exc.__cause__
            if not isinstance(cause, RunnerRequired):
                raise
            raise module.WorkspaceReaderError(503, "runner_required", cause.reason) from cause

    return read
