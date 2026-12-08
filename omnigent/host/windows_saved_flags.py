"""Fork (Windows): a host started from an old terminal still uses the saved release flags.

``omnigent features set`` writes ``HKCU\\Environment``, which only new processes
inherit. A host restarted from a terminal opened earlier would keep the old (or no)
``OMNIGENT_FEATURES`` and forward that to its runners. At host start, when the process
has no value, this reads the saved user value instead.
"""

from __future__ import annotations

import functools
import logging
import os
from collections.abc import Callable, MutableMapping
from typing import Any

import click

from omnigent._platform import IS_WINDOWS
from omnigent.server.feature_flags import FEATURES_ENV_VAR

logger = logging.getLogger(__name__)


def apply_saved_features(environ: MutableMapping[str, str] | None = None) -> str | None:
    """Fill ``OMNIGENT_FEATURES`` in *environ* from the saved user environment.

    A value already in *environ* (even empty) wins and is never merged with the
    saved one. Does nothing off Windows.

    :param environ: Environment to update; defaults to ``os.environ``.
    :returns: The saved value that was applied, or ``None`` when nothing changed.
    """
    if not IS_WINDOWS:
        return None
    target = os.environ if environ is None else environ
    if FEATURES_ENV_VAR in target:
        logger.info("Host release flags come from the process environment")
        return None
    from omnigent.features_cli import read_user_environment_value

    saved = read_user_environment_value()
    if saved is None:
        return None
    target[FEATURES_ENV_VAR] = saved
    logger.info("Host release flags come from the saved Windows user environment")
    return saved


def wrap_host_callback(command: click.Command) -> click.Command:
    """Apply the saved flags when ``omnigent host`` itself starts a host.

    Management subcommands (``status``, ``stop``, ...) do not start one.
    """
    original: Callable[..., Any] | None = command.callback
    if original is None:
        return command

    @functools.wraps(original)
    def callback(*args: Any, **kwargs: Any) -> Any:
        if click.get_current_context().invoked_subcommand is None:
            apply_saved_features()
        return original(*args, **kwargs)

    command.callback = callback
    return command
