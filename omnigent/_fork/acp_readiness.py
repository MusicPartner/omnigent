"""Report an ACP agent as ready only when its program is on the host.

Upstream reduces every ``acp:<slug>`` to ``acp``, which is ready once any agent is configured.
The logic lives in ``omnigent/onboarding/fork_acp_readiness.py``.
"""

from __future__ import annotations

import functools
from typing import Any

from omnigent._fork.patches import Patch, register

_READINESS = "omnigent.onboarding.harness_readiness"


def _configured_map(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def configured_harness_map() -> dict[str, Any]:
        from omnigent.onboarding.fork_acp_readiness import ACP_PREFIX, acp_availability

        return {
            harness: acp_availability(harness) if harness.startswith(ACP_PREFIX) else state
            for harness, state in original().items()
        }

    return configured_harness_map


def _is_configured(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def harness_is_configured(harness: str) -> bool:
        from omnigent.onboarding.fork_acp_readiness import ACP_PREFIX, acp_availability

        # Must agree with the map: a True against its "binary-missing" makes the host
        # repeat the full probe every few seconds.
        if harness.startswith(ACP_PREFIX):
            return acp_availability(harness) is True
        return original(harness)

    return harness_is_configured


register(
    Patch(
        _READINESS,
        "configured_harness_map",
        _configured_map,
        "f594ecb92a435406",
        "report an ACP agent whose program is missing as binary-missing",
    )
)
register(
    Patch(
        _READINESS,
        "harness_is_configured",
        _is_configured,
        "979d741ab8bc4909",
        "refuse to launch an ACP agent whose program is missing",
    )
)
