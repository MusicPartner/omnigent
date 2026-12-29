"""Claude Code's ``PreSkillShellCommand`` hook: judge the command like the same Bash call.

Claude Code can only block here, never ask, so an ask waits for its approval card on the
server, and policies that cannot be asked are a denial. A failure exits non-zero, which
blocks the command because the hook is registered with ``onFailure: "block"``. So does a
command nobody judged: only a session with policies gets this hook, so its state is missing.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
from typing import Any


def main(argv: list[str] | None = None) -> int:
    """Answer the hook payload on stdin with the policy hook's verdict for a tool call."""
    parser = argparse.ArgumentParser(prog=f"python -m {__name__}")
    parser.add_argument("--bridge-dir", required=True)
    parser.add_argument("--temp-root", required=True)
    parser.add_argument("--ask-launcher")
    args = parser.parse_args(argv)
    # The bridge trusts only folders under the runner's temp root; Claude's may differ.
    tempfile.tempdir = args.temp_root

    from omnigent.harnesses.claude_native import hook
    from omnigent.harnesses.claude_native.hook_facts import believe
    from omnigent.native import native_policy_hook

    if args.ask_launcher:
        believe(args.ask_launcher)
    payload = {**json.load(sys.stdin), "hook_event_name": "PreToolUse"}
    sys.stdin = io.StringIO(json.dumps(payload))
    os.environ[native_policy_hook.POLICY_UNAVAILABLE_ACTION_ENV] = "deny"
    ask_policies = native_policy_hook.post_evaluate_with_retry
    asked = False

    def ask(*request: Any, **options: Any) -> Any:
        nonlocal asked
        asked = True
        return ask_policies(*request, **options)

    native_policy_hook.post_evaluate_with_retry = ask
    answer = io.StringIO()
    with contextlib.redirect_stdout(answer):
        code = hook.main(["evaluate-policy", "--bridge-dir", args.bridge_dir])
    sys.stdout.write(answer.getvalue())
    if not asked and not answer.getvalue():
        # The policy hook stays silent for a session it does not know, which allows the command.
        print("Omnigent could not check this command: start the session again", file=sys.stderr)
        return 1
    return code


if __name__ == "__main__":
    raise SystemExit(main())
