"""Pane probing helpers for terminal backends that name their own mux target."""

from __future__ import annotations


def pane_tmux_target(instance: object | None) -> str:
    """Return the mux target a pane probe addresses, ``"main"`` unless the backend names one.

    :param instance: Terminal instance for the pane, or ``None`` when it is not registered.
    """
    return getattr(instance, "tmux_target", None) or "main"
