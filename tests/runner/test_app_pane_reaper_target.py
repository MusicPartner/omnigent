"""The pane reaper probes the terminal's own tmux target, not a fixed name."""

from __future__ import annotations

import pytest

from omnigent.runner.windows_panes import pane_tmux_target as _pane_tmux_target


class _TargetNamed:
    tmux_target = "omnigent-claude-main-1a2b"


class _NoTarget:
    pass


class _EmptyTarget:
    tmux_target = ""


def test_pane_probe_uses_backend_named_target() -> None:
    """A psmux-style pane is probed by its persisted target, so its busy signals fire."""
    assert _pane_tmux_target(_TargetNamed()) == "omnigent-claude-main-1a2b"


@pytest.mark.parametrize("instance", [None, _NoTarget(), _EmptyTarget()])
def test_pane_probe_falls_back_to_main(instance: object) -> None:
    """Plain tmux panes, or no instance at all, keep the session named ``main``."""
    assert _pane_tmux_target(instance) == "main"


def test_reaper_resolves_the_probe_target_from_the_registry_instance() -> None:
    """The reaper reads the registry once and probes the target that instance names."""
    import inspect
    import re

    from omnigent.runner import app

    source = inspect.getsource(app)
    assert len(re.findall(r"pane_tmux_target\(instance\)", source)) == 1
    assert '_pane_reaper_registry.get(conv_id, pane.terminal_name, "main")' in source
    block = source.split("pane_tmux_target(instance)")[0].rsplit("instance = ", 1)[1]
    assert block.startswith("_pane_reaper_registry.get(")
