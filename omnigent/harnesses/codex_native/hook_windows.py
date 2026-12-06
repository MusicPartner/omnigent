"""Windows entry point for the Codex policy hook.

Runs :func:`omnigent.harnesses.codex_native.hook.main` with ``hook`` imported as a
module, so the fork patches apply to it (a module run with ``python -m`` executes
as ``__main__`` and is not patched). The module name keeps the
``omnigent.harnesses.codex_native.hook`` prefix that hook discovery matches.
"""

from __future__ import annotations

import sys

from omnigent.harnesses.codex_native.hook import main

if __name__ == "__main__":
    sys.exit(main())
