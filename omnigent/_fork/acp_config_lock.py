"""``omni setup`` changes the ACP agent list under the lock the Settings form takes.

Each wrapped function reads the list, asks the person and saves it, so a save from the web in
between would be lost.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from types import ModuleType

from omnigent._fork.patches import Patch, register


def _locked(original: Callable[..., None], _module: ModuleType) -> Callable[..., None]:
    @functools.wraps(original)
    def run(*args: str) -> None:
        from omnigent.onboarding.fork_acp_agents import acp_config_lock

        with acp_config_lock():
            original(*args)

    return run


for _attr, _fingerprint in (
    ("_add_acp_agent", "a5dde680020fafe7"),
    ("_import_openclaw_agents", "b22d37298f66f38d"),
    ("_manage_acp_agent", "649e546f604fb718"),
):
    register(
        Patch(
            "omnigent.cli_config",
            _attr,
            _locked,
            _fingerprint,
            "a save from the web is not lost while omni setup changes the ACP agents",
        )
    )
