"""Fold a routed session's Claude settings file into Omnigent's launch settings.

Claude Code keeps only the last ``--settings``, so the settings file a project
connection adds would lose to the one Omnigent appends. The runner marks a
launch that a project connection routes; only that launch has its ``--settings``
values merged into Omnigent's file. Any other launch keeps upstream's handling.

A managed connection also pins its endpoint and model in that file's ``env``, so
no user or repository settings file can redirect the managed key elsewhere.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from pathlib import Path
from typing import Any

_routed_launch: ContextVar[bool] = ContextVar("claude_routed_launch", default=False)


_settings_env: ContextVar[Mapping[str, str] | None] = ContextVar(
    "claude_launch_settings_env", default=None
)


def mark_launch(*, routed: bool, settings_env: Mapping[str, str]) -> None:
    """Say how the next ``augment_claude_args`` call in this context treats its settings file.

    Every native launch calls this, so an earlier launch's mark never carries over.

    :param routed: Whether a project connection routes the launch (merge ``--settings``).
    :param settings_env: Variables to pin in the file's ``env``; empty pins nothing.
    """
    _routed_launch.set(routed)
    _settings_env.set(dict(settings_env))


def wrap_augment_claude_args(original: Callable[..., list[str]], module: Any) -> Any:
    """Return ``augment_claude_args`` that merges a marked launch's settings files.

    :param original: Upstream ``augment_claude_args``.
    :param module: ``omnigent.harnesses.claude_native.bridge``, for its JSON writer.
    """

    @functools.wraps(original)
    def augment(claude_args: tuple[str, ...], *args: Any, **kwargs: Any) -> list[str]:
        settings_env = _settings_env.get()
        _settings_env.set(None)
        result = merged(claude_args, *args, **kwargs)
        if settings_env:
            from omnigent.runner.managed_connection_delivery import pin_claude_settings_env

            pin_claude_settings_env(result, settings_env)
        return result

    def merged(claude_args: tuple[str, ...], *args: Any, **kwargs: Any) -> list[str]:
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
