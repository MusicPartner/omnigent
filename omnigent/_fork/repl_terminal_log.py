"""Log level for a failed REPL terminal auto-create (all platforms).

Windows terminals cannot host Claude model access, so creating the REPL
terminal for such a session is refused on purpose. That refusal is expected and
logs once at INFO; any other failure keeps its ERROR traceback.
"""

from __future__ import annotations

import logging


class ModelAccessUnsupported(RuntimeError):
    """The terminal backend cannot host a model-access terminal (expected, not a fault)."""


def log_repl_create_failure(
    logger: logging.Logger, exc: BaseException, message: str, session_id: str
) -> None:
    """Log a REPL terminal failure: INFO without traceback if expected, else ERROR with it.

    :param logger: Logger of the calling module.
    :param exc: The exception being handled.
    :param message: ``%s``-style message taking the session id.
    :param session_id: Session the terminal was for.
    """
    if isinstance(exc, ModelAccessUnsupported):
        logger.info("%s (skipped: %s)", message % session_id, exc)
        return
    logger.error(message, session_id, exc_info=exc)
