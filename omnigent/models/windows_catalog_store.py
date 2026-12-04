"""Re-check an empty stored model catalog soon instead of serving it for the full TTL.

A harness can answer a model probe with an empty picker for a moment (Claude Code did
right after an update), and the store then served "no models" to every host for an hour.
An empty catalog older than a minute now counts as stale, so the store keeps serving it
while one background probe refreshes it; a genuinely empty picker is re-checked at most
once a minute.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from omnigent._platform import IS_WINDOWS

EMPTY_CATALOG_RECHECK_S = 60.0


def wrap_catalog_is_stale(
    module: Any, original: Callable[[str, str], bool]
) -> Callable[..., bool]:
    """Also report an empty catalog past :data:`EMPTY_CATALOG_RECHECK_S` as stale."""

    @functools.wraps(original)
    def catalog_is_stale(harness: str, fingerprint: str) -> bool:
        stale = original(harness, fingerprint)
        if stale or not IS_WINDOWS:
            return stale
        age = module.catalog_age_s(harness, fingerprint)
        if age is None or age <= EMPTY_CATALOG_RECHECK_S:
            return False
        return module.read_catalog(harness, fingerprint) == []

    return catalog_is_stale
