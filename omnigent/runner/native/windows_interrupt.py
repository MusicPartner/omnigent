"""Windows Codex-native stop: release the owned app server and terminals."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi.responses import JSONResponse, Response

if TYPE_CHECKING:
    from omnigent.runner.native.interrupt import NativeInterruptRunner


async def codex_stop(runner: NativeInterruptRunner, conv_id: str) -> Response:
    """Tear down a Codex-native session's app server and terminals.

    :param runner: The interrupt runner handling the stop.
    :param conv_id: Session being stopped.
    :returns: ``204`` once teardown is confirmed, else ``503``.
    """
    from omnigent.runner.native.orchestration import teardown_codex_native_app_server

    try:
        await teardown_codex_native_app_server(conv_id)
        await runner._teardown_session_terminals(conv_id, strict=True)
    except Exception as exc:
        runner._logger.warning("Codex-native stop failed for %s", conv_id, exc_info=True)
        return JSONResponse(
            status_code=503,
            content={
                "error": "codex_native_stop_failed",
                "detail": runner._client_safe_error_detail(exc, context="codex-native stop"),
            },
        )
    runner.clear_pending_interrupt(conv_id)
    runner._publish_event(conv_id, {"type": "session.status", "status": "idle"})
    # Strict teardown succeeded, so this ``cancelled`` is confirmed.
    delivery_ack = runner._mark_subagent_terminal_and_wake(
        conv_id, status="cancelled", output=None, confirmed_cancellation=True
    )
    if not delivery_ack.delivered and (
        delivery_ack.entry is not None or conv_id in runner._session_sub_agent_names
    ):
        runner._logger.warning(
            "Codex-native stop succeeded but sub-agent delivery was "
            "not confirmed; session=%s reason=%s",
            conv_id,
            delivery_ack.reason,
        )
    return Response(status_code=204)
