"""Windows bearer-token entry point: SDK mint, then the ambient ``DATABRICKS_BEARER``.

Run as ``python -m omnigent.inner.windows_databricks_token --host <h> [--profile <p>]``.
Replaces the POSIX ``sh``/``jq`` helper script, which cannot run under ``cmd``.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import threading

from omnigent.inner import databricks_token

# Bounds the mint when an ambient bearer can stand in, as the POSIX script does.
AMBIENT_BEARER_MINT_TIMEOUT_S = 15.0


def _mint(argv: list[str] | None, timeout_s: float | None) -> str:
    captured = io.StringIO()
    worker = threading.Thread(target=databricks_token.main, args=(argv,), daemon=True)
    # Swapped in the caller's thread, so a hung mint cannot keep stdout redirected.
    with contextlib.redirect_stdout(captured):
        worker.start()
        worker.join(timeout_s)
    return "" if worker.is_alive() else captured.getvalue().strip()


def main(argv: list[str] | None = None) -> int:
    """Print a bearer token, or nothing when none can be minted."""
    ambient = os.environ.get("DATABRICKS_BEARER", "").strip()
    token = _mint(argv, AMBIENT_BEARER_MINT_TIMEOUT_S if ambient else None) or ambient
    if token:
        sys.stdout.write(token + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
