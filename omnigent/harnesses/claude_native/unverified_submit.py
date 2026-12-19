"""Confirm a Claude-native submit whose draft was never seen in the input box.

A tall prompt pasted into a pane of a few rows can leave no visible draft, so the
submit Enter goes out blind. These helpers grow such a pane to look again, and
otherwise confirm the turn from the transcript or the pane instead of finishing
silently. Bridge helpers and timeouts are read from the bridge module at call time.
"""

from __future__ import annotations

import time
from pathlib import Path

from omnigent.harnesses.claude_native import delivery_diagnostics
from omnigent.harnesses.claude_native.submit_verification import (
    SubmitBoundary,
    has_fresh_user_prompt,
)

# Rows below which a pane is grown before the draft is looked for again.
MIN_COMPOSER_PANE_ROWS = 24


def recheck_draft_in_tall_pane(
    socket_path: str,
    tmux_target: str,
    *,
    needle: str,
    tail_needle: str,
    fallback_pane: str,
) -> tuple[bool, str]:
    """
    Grow a pane shorter than 24 rows to 24 rows, then look for the draft again.

    :param fallback_pane: The last capture, e.g. a pane of 5 rows without the draft.
    :returns: ``(draft_seen, pane)``; the fallback pane when the pane is tall
        enough already or cannot grow.
    """
    from omnigent.harnesses.claude_native import bridge

    if len(fallback_pane.splitlines()) >= MIN_COMPOSER_PANE_ROWS:
        return False, fallback_pane
    with bridge._usable_composer_height(socket_path, tmux_target) as grew:
        if not grew:
            return False, fallback_pane
        deadline = time.monotonic() + bridge._PASTE_COMMIT_TIMEOUT_S
        pane = fallback_pane
        while time.monotonic() < deadline:
            time.sleep(bridge._CLAUDE_READY_POLL_INTERVAL_S)
            pane = bridge._capture_pane(socket_path, tmux_target)
            if bridge._draft_in_input_box(pane, needle, tail_needle=tail_needle):
                return True, pane
        return False, pane


def confirm_unverified_submit(
    socket_path: str,
    tmux_target: str,
    *,
    needle: str,
    tail_needle: str,
    bridge_dir: Path,
    submit_boundary: SubmitBoundary | None,
    submitted_text: str,
    echoes_before: int,
) -> None:
    """
    Confirm a submit whose draft was never seen, or fail instead of finishing silently.

    Accepts a fresh transcript user record, a new echo of the message above the
    composer, or a draft that appears and then clears. A draft that shows up late
    gets the normal Enter retries. Without a transcript boundary, only the
    pane can confirm delivery.

    :param needle: Draft marker from the bridge's ``_submit_needle``; empty skips the check.
    :param submit_boundary: Transcript boundary captured before the Enter.
    :param submitted_text: Full submitted text, for the transcript match.
    :param echoes_before: Needle count in the pane before the paste.
    :raises ClaudeMessageNotAccepted: The draft stayed in the input box.
    :raises RuntimeError: Nothing showed the message arriving within the window.
    """
    from omnigent.harnesses.claude_native import bridge

    if not needle:
        return
    timeout_s = bridge._SUBMIT_VERIFY_TIMEOUT_S
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        time.sleep(bridge._CLAUDE_READY_POLL_INTERVAL_S)
        if submit_boundary is not None and has_fresh_user_prompt(submit_boundary, needle):
            delivery_diagnostics.record_details(verification="turn_recorded")
            return
        pane = bridge._capture_pane(socket_path, tmux_target)
        if not pane.strip():
            continue
        if bridge._draft_in_input_box(pane, needle, tail_needle=tail_needle):
            bridge._logger.info(
                "claude-native: draft appeared after the unverified submit; retrying Enter"
            )
            if bridge._verify_submit_accepted(
                socket_path,
                tmux_target,
                needle=needle,
                tail_needle=tail_needle,
                what="submitted message",
                bridge_dir=bridge_dir,
                submit_boundary=submit_boundary,
                submitted_text=submitted_text,
            ):
                delivery_diagnostics.record_details(verification="draft_absent")
                return
            raise bridge.ClaudeMessageNotAccepted(
                f"Claude Code did not accept the submitted message within "
                f"{timeout_s}s (the draft is still in the input box). "
                "The message was not delivered."
            )
        # A leading blank line can leave the pasted text below the prompt after Enter.
        transcript, _, _ = pane.rpartition(bridge._CLAUDE_PROMPT_GLYPH)
        if transcript.count(needle) > echoes_before:
            delivery_diagnostics.record_details(verification="draft_absent")
            return
    raise RuntimeError(
        f"Claude Code did not show the submitted message within {timeout_s}s, "
        "so delivery could not be confirmed. Inspect the terminal before resending; "
        "the message may still be delivered."
    )
