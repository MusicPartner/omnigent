"""Windows transport for Claude Code's managed-memory ``PreToolUse`` permission hook.

On POSIX this hook is a curl call to the runner's relay. Native Windows has no
shell to run it, so this stdlib-only module posts the same payload instead. The
relay owns the decision; this module only carries the request and the answer.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

RELAY_PATH = "/hook/claude/memory-permission"
# The relay refuses a larger body.
_MAX_PAYLOAD_BYTES = 1_048_576
_TIMEOUT_S = 3.0


def main(argv: list[str] | None = None) -> int:
    """
    Post the hook payload to the relay and print the relay's answer.

    :param argv: Arguments after the program name, e.g. ``["--bridge-dir", "C:/b/1"]``;
        ``None`` reads :data:`sys.argv`.
    :returns: ``0`` with the relay's JSON on stdout, or ``1`` when the relay could not
        be asked. Claude treats 1 as a non-blocking error and reviews the call itself.
    """
    parser = argparse.ArgumentParser(prog=f"python -m {__name__}")
    parser.add_argument("--bridge-dir", required=True)
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        payload = sys.stdin.buffer.read(_MAX_PAYLOAD_BYTES + 1)
        if len(payload) > _MAX_PAYLOAD_BYTES:
            raise ValueError("payload exceeds 1 MiB")
        relay = json.loads((Path(args.bridge_dir) / "tool_relay.json").read_text(encoding="utf-8"))
        request = urllib.request.Request(
            relay["url"].rstrip("/") + RELAY_PATH,
            data=payload,
            headers={
                "Authorization": "Bearer " + relay["token"],
                "Content-Type": "application/json",
            },
            method="POST",
        )
        # The relay is local: never send its token through a configured proxy.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=_TIMEOUT_S) as response:
            answer = response.read()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"omnigent memory-permission hook: {type(exc).__name__}", file=sys.stderr)
        return 1
    sys.stdout.buffer.write(answer)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
