"""Fold a routed session's Claude settings file into Omnigent's launch settings.

Claude Code keeps only the last ``--settings``, so the settings file a project
connection adds would lose to the one Omnigent appends. The runner marks a
launch that a project connection routes; only that launch has its ``--settings``
values merged into Omnigent's file. Any other launch keeps upstream's handling.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path
from typing import Any

_routed_launch: ContextVar[bool] = ContextVar("claude_routed_launch", default=False)


def mark_routed_launch() -> None:
    """Merge ``--settings`` for the next ``augment_claude_args`` call in this context."""
    _routed_launch.set(True)


def wrap_augment_claude_args(original: Callable[..., list[str]], module: Any) -> Any:
    """Return ``augment_claude_args`` that merges a marked launch's settings files.

    :param original: Upstream ``augment_claude_args``.
    :param module: ``omnigent.harnesses.claude_native.bridge``, for its JSON writer.
    """

    @functools.wraps(original)
    def augment(claude_args: tuple[str, ...], *args: Any, **kwargs: Any) -> list[str]:
        if not _routed_launch.get():
            return original(claude_args, *args, **kwargs)
        _routed_launch.set(False)
        from omnigent.project_connections import merge_claude_settings, split_settings_args

        passthrough, values = split_settings_args(claude_args)
        if not values:
            return original(claude_args, *args, **kwargs)
        result = original(tuple(passthrough), *args, **kwargs)
        # Omnigent's own settings file is the last --settings of the augmented args.
        settings_path = Path(split_settings_args(result)[1][-1])
        ours = json.loads(settings_path.read_text(encoding="utf-8"))
        module._write_json_file(settings_path, merge_claude_settings(ours, values))
        return result

    return augment
