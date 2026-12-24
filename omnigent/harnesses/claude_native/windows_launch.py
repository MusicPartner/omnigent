"""Native Windows launch helpers for the Claude native wrapper."""

from __future__ import annotations

import shutil

import click

from omnigent._platform import IS_WINDOWS
from omnigent.native.mux import psmux_on_path, terminal_mux_program


def mux_program() -> str:
    """Return the host terminal multiplexer executable name."""
    return terminal_mux_program(windows=IS_WINDOWS)


def preflight_mux() -> None:
    """Fail when the host multiplexer is missing from the local PATH.

    :raises click.ClickException: When the multiplexer cannot be found.
    """
    mux = mux_program()
    found = psmux_on_path() if IS_WINDOWS else shutil.which(mux)
    if found is None:
        raise click.ClickException(
            f"{mux} was not found on local PATH. The native Claude wrapper "
            f"launches Claude through the local runner's {mux} terminal."
        )
