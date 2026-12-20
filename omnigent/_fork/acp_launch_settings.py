"""Launch settings for the ACP agents a host defines: names, slug shape and route acceptance."""

from __future__ import annotations

import functools
import re
from collections.abc import Callable
from typing import Any

from omnigent._fork.patches import Patch, register

ACP_HARNESS_PREFIX = "acp:"
VALUE_NOT_SHOWN = "(value not shown)"
ACP_OMNIGENT_MCP_SERVER = "omnigent"
# What ``slugify`` can produce, bounded so a host cannot mint absurd names.
_SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_MAX_SLUG_LENGTH = 48


def is_acp_slug(slug: str) -> bool:
    return len(slug) <= _MAX_SLUG_LENGTH and _SLUG_PATTERN.fullmatch(slug) is not None


class AcpLaunchSettingsHarnesses(frozenset[str]):
    """``SUPPORTED_HARNESSES`` that also accepts the builtin ACP CLIs and ``acp:<slug>``.

    The host owns the agent config, so a slug that only this server lacks passes on shape.
    """

    def __contains__(self, harness: object) -> bool:
        if isinstance(harness, str) and harness.startswith(ACP_HARNESS_PREFIX):
            return is_acp_slug(harness.removeprefix(ACP_HARNESS_PREFIX))
        from omnigent.acp_cli_harnesses import ACP_CLI_HARNESSES

        return super().__contains__(harness) or harness in ACP_CLI_HARNESSES


def _route_canonicalize(original: Callable[[str], str | None], _module: Any) -> Any:
    """Keep ``acp:<slug>`` intact: canonicalization would collapse it to ``acp``."""

    @functools.wraps(original)
    def canonicalize_harness(harness: str) -> str | None:
        if harness.startswith(ACP_HARNESS_PREFIX):
            return harness
        return original(harness)

    return canonicalize_harness


for _name, _value in (
    ("ACP_HARNESS_PREFIX", ACP_HARNESS_PREFIX),
    ("VALUE_NOT_SHOWN", VALUE_NOT_SHOWN),
    ("ACP_OMNIGENT_MCP_SERVER", ACP_OMNIGENT_MCP_SERVER),
):
    register(
        Patch(
            "omnigent.host.harness_startup",
            _name,
            lambda _original, _module, value=_value: value,
            None,
            "name the ACP launch-settings constants",
            create=True,
        )
    )
register(
    Patch(
        "omnigent.server.routes.harness_startup",
        "canonicalize_harness",
        _route_canonicalize,
        "bbe3e3fff437b4e0",
        "keep the acp:<slug> agent slug through the launch-settings route",
    )
)
