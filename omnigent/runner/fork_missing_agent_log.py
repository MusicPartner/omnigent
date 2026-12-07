"""Log a session whose agent is gone as one line, not a traceback (fork patch).

Deleting a session while its background title is still being generated makes the spec
resolver find no agent. That is an expected outcome, so the request keeps its 503
``spec_resolver_failed`` answer but the runner log gets a single line.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from typing import Any

_logger = logging.getLogger("omnigent.runner.app")


def wrap_spec_resolve_error_detail(module: Any, original: Callable[[BaseException], str]) -> Any:
    """Return *original* with the missing-agent case logged without a traceback.

    :param module: The patched ``omnigent.runner.app`` module.
    :param original: Upstream ``_spec_resolve_error_detail``.
    """

    @functools.wraps(original)
    def wrapper(exc: BaseException) -> str:
        if not isinstance(exc, module.SessionAgentMissingError):
            return original(exc)
        from omnigent.process_logging import process_log_reference

        _logger.info("spec resolve found no agent for the session: %s", exc)
        cause = module._native_runtime._native_terminal_start_failure_cause(exc)
        return (
            f"Could not load the agent spec ({cause}). Request failed on the runner; "
            f"see the runner log for details: {process_log_reference('runner')}"
        )

    return wrapper
