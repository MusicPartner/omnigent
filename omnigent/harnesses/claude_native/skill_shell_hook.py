"""Claude Code's ``PreSkillShellCommand`` hook: judge the command like the same Bash call.

Claude Code can only block here, never ask, so an ask waits for its approval card on the
server, and policies that cannot be asked are a denial. A failure exits non-zero, which
blocks the command because the hook is registered with ``onFailure: "block"``.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import tempfile


def main(argv: list[str] | None = None) -> int:
    """Answer the hook payload on stdin with the policy hook's verdict for a tool call."""
    parser = argparse.ArgumentParser(prog=f"python -m {__name__}")
    parser.add_argument("--bridge-dir", required=True)
    parser.add_argument("--temp-root", required=True)
    args = parser.parse_args(argv)
    # The bridge trusts only folders under the runner's temp root; Claude's may differ.
    tempfile.tempdir = args.temp_root

    from omnigent.harnesses.claude_native import hook
    from omnigent.native.native_policy_hook import POLICY_UNAVAILABLE_ACTION_ENV

    payload = {**json.load(sys.stdin), "hook_event_name": "PreToolUse"}
    sys.stdin = io.StringIO(json.dumps(payload))
    os.environ[POLICY_UNAVAILABLE_ACTION_ENV] = "deny"
    return hook.main(["evaluate-policy", "--bridge-dir", args.bridge_dir])


if __name__ == "__main__":
    raise SystemExit(main())
