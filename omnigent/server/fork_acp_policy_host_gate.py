"""Refuse ACP launches to hosts that would ignore the server's all-tools setting.

While the server sends ``acp_policy.all_tools: true``, a host too old to read that
launch-frame key would run the Copilot CLI without the policy hook. Such a host does not
advertise :data:`~omnigent.inner.acp_policy_server_setting.CAP_HOST_SETTING`. The server
knows an ACP agent only as ``acp:<slug>``; its command, and so whether it is the Copilot
CLI, lives in the host's config. Every generic ACP launch to such a host is therefore
answered as a harness refusal instead of being sent.
"""

from __future__ import annotations

import functools
import json
import logging
from collections.abc import Callable, Collection
from typing import Any

from omnigent._fork.central_settings import state
from omnigent.host.frames import HARNESS_NOT_CONFIGURED_ERROR_CODE
from omnigent.inner import acp_policy_server_setting

_logger = logging.getLogger(__name__)
_LAUNCH_RUNNER_KIND = "host.launch_runner"


def launch_refusal(
    host_id: str, capabilities: Collection[str], data: str
) -> tuple[object, str] | None:
    """The request id and reason when frame *data* must not reach the host, else ``None``.

    :param host_id: The target host, e.g. ``"host_a1b2"``.
    :param capabilities: The capabilities in the host's hello frame.
    :param data: The encoded frame about to be sent.
    """
    if (
        state.central_value(acp_policy_server_setting.SETTING_NAME, cached=True) is not True
        or acp_policy_server_setting.CAP_HOST_SETTING in capabilities
        or _LAUNCH_RUNNER_KIND not in data
    ):
        return None
    payload = json.loads(data)
    if not isinstance(payload, dict) or payload.get("kind") != _LAUNCH_RUNNER_KIND:
        return None
    harness = payload.get("harness")
    if not isinstance(harness, str) or not (harness == "acp" or harness.startswith("acp:")):
        return None
    return payload.get("request_id"), (
        f"Host {host_id!r} runs an Omnigent version that cannot apply this server's "
        "acp_policy.all_tools setting, so an ACP agent such as the Copilot CLI would skip "
        "policy checks there. Upgrade Omnigent on that host, then try again."
    )


def wrap_send_text(original: Callable[..., None]) -> Callable[..., None]:
    """Answer a refused launch frame as the host's own refusal instead of sending it."""

    @functools.wraps(original)
    def send_text(self: Any, conn: Any, data: str) -> None:
        refusal = launch_refusal(conn.host_id, conn.hello.capabilities, data)
        if refusal is None:
            original(self, conn, data)
            return
        request_id, message = refusal
        _logger.warning("refused an ACP launch: %s", message)
        future = conn.pending_launches.pop(request_id, None)
        if future is not None and not future.done():
            future.set_result(
                {
                    "status": "failed",
                    "error": message,
                    "error_code": HARNESS_NOT_CONFIGURED_ERROR_CODE,
                }
            )

    return send_text
