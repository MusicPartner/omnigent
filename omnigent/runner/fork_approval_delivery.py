"""Approval verdicts whose asker may be gone, and native panes still waiting on one."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping

import httpx

from omnigent.harness_aliases import is_native_harness

# The runner app's logger name: these are its events, filtered and read with the rest.
_logger = logging.getLogger("omnigent.runner.app")


def report_undeliverable_verdict(
    conv_id: str,
    elicitation_id: object,
    *,
    harness: str | None,
    turn_running: bool,
    publish_turn_status: Callable[..., None],
) -> None:
    """Log a verdict nothing can receive and, while its turn runs, flag the session.

    A native session has no harness subprocess by design: Codex native verdicts reach
    the app-server through its forwarder's hook wait, so only the forwarder's absence
    strands them. Other native harnesses are left alone.
    """
    if harness == "codex-native":
        from omnigent.harnesses.codex_native.forwarder import forwarder_is_running

        if forwarder_is_running(conv_id):
            return
    elif is_native_harness(harness):
        return
    _logger.warning(
        "approval verdict for session %s card %s cannot be delivered: the process "
        "that asked is gone",
        conv_id,
        elicitation_id,
        extra={"session_id": conv_id},
    )
    # A late click on an old card must not fail a turn that already finished.
    if not turn_running:
        return
    publish_turn_status(
        conv_id,
        "failed",
        error={
            "code": "approval_verdict_undelivered",
            "message": (
                "Your answer arrived after the agent process that asked had stopped, "
                "so it could not be delivered. Send a message to continue."
            ),
        },
    )


async def pane_waits_on_approval(
    server_client: httpx.AsyncClient, conv_id: str, params: Mapping[str, str]
) -> bool:
    """Whether the idle reaper must leave a native pane for an unanswered card.

    Only Claude's hook leaves a marker the busy check reads; the other native
    harnesses wait in a forwarder or reader that the reap tears down with the
    pane, so a verdict given afterwards has nothing left to receive it.

    :param params: Query parameters of the session metadata read.
    :returns: ``True`` when a card is pending, or when the server cannot be asked.
    """
    try:
        # custom-lint: disable-next=server-call-retry -- a failed read keeps the pane
        resp = await server_client.get(f"/v1/sessions/{conv_id}", params=params, timeout=10.0)
        body = resp.json() if resp.status_code == 200 else None
    except Exception:  # noqa: BLE001 - any failure to ask the server keeps the pane
        return True
    if isinstance(body, dict) and body.get("pending_elicitations"):
        _logger.info(
            "native pane reaper: conversation %s waits on an approval; leaving it",
            conv_id,
            extra={"session_id": conv_id},
        )
        return True
    return False
