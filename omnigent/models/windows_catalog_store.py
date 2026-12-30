"""Windows fixes for the stored model catalog.

Re-check an empty stored model catalog soon instead of serving it for the full TTL.

A harness can answer a model probe with an empty picker for a moment (Claude Code did
right after an update), and the store then served "no models" to every host for an hour.
An empty catalog older than a minute now counts as stale, so the store keeps serving it
while one background probe refreshes it; a genuinely empty picker is re-checked at most
once a minute.
"""

from __future__ import annotations

import functools
import json
import time
from collections.abc import Callable
from typing import Any

from omnigent._platform import IS_WINDOWS
from omnigent.windows_file_locks import write_text_atomically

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


def wrap_write_catalog(module: Any, original: Callable[..., None]) -> Callable[..., None]:
    """On Windows, create the temporary file once instead of through ``tempfile.mkstemp``.

    ``mkstemp`` retries an access-denied name on Windows practically forever, so a catalog
    folder the host cannot write hung the probe instead of logging a warning.
    """

    @functools.wraps(original)
    def write_catalog(harness: str, fingerprint: str, rows: list[dict[str, Any]]) -> None:
        if not IS_WINDOWS:
            original(harness, fingerprint, rows)
            return
        path = module.catalog_path(harness, fingerprint)
        payload = {
            "harness": harness,
            "fingerprint": fingerprint,
            "written_at": time.time(),
            "models": rows,
        }
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # One try: whoever asked for the models waits for it, and the next probe writes again.
            write_text_atomically(path, json.dumps(payload, separators=(",", ":")), attempts=1)
        except OSError:
            module._logger.warning(
                "could not persist the %s model catalog", harness, exc_info=True
            )

    return write_catalog
