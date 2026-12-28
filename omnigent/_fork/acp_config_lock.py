"""What the Settings form for ACP agents needs of upstream's own reader and writer.

``omni setup`` changes the list under the lock the form takes: each wrapped function reads the
list, asks the person and saves it, so a save from the web in between would be lost. A refused
``env_passthrough`` entry is reported without the entry, which may hold a key.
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


def _without_values(
    original: Callable[[object], tuple[str, ...]], _module: ModuleType
) -> Callable[[object], tuple[str, ...]]:
    @functools.wraps(original)
    def parse_env_passthrough(raw: object) -> tuple[str, ...]:
        try:
            return original(raw)
        except ValueError as exc:
            if "not values" not in str(exc):
                raise
            raise ValueError(
                "acp agent env_passthrough must list variable NAMES, not values. "
                "Export the variable in the environment and name it here."
            ) from None

    return parse_env_passthrough


register(
    Patch(
        "omnigent.onboarding.acp_auth",
        "parse_env_passthrough",
        _without_values,
        "4a024bfc139026b5",
        "a key written into env_passthrough never reaches an error text or a log",
    )
)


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
