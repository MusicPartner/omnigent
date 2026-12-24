"""Keep a ``request_secret`` answer out of the server's stored verdicts.

Resolving an elicitation that no server-side waiter holds leaves its verdict,
form content included, in ``_harness_pre_resolved_elicitations`` for a while,
so a re-parked native hook can adopt it. A secret card is answered by the SDK
harness, never by a native hook, so its tombstone is dropped as soon as the
verdict has been forwarded. Wired by :mod:`omnigent._fork.request_secret`.
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from typing import Any

from omnigent.inner.request_secret_tool import is_secret_params


def is_pending_secret(session_id: str, elicitation_id: str) -> bool:
    """Whether *elicitation_id* is a ``request_secret`` card pending on *session_id*."""
    from omnigent.runtime import pending_elicitations

    pending = pending_elicitations.lookup(elicitation_id, conversation_id=session_id)
    return pending is not None and is_secret_params(pending[1].get("params"))


def wrap_resolve_elicitation(
    original: Callable[..., Awaitable[None]],
) -> Callable[..., Awaitable[None]]:
    """Resolve as usual, then drop a secret card's verdict from the tombstones."""

    @functools.wraps(original)
    async def _resolve_elicitation(
        session_id: str, data: dict[str, Any], *args: Any, **kwargs: Any
    ) -> None:
        elicitation_id = data.get("elicitation_id") if isinstance(data, dict) else None
        # Checked first: resolving drains the pending entry that marks the card.
        if not isinstance(elicitation_id, str) or not is_pending_secret(
            session_id, elicitation_id
        ):
            await original(session_id, data, *args, **kwargs)
            return
        from omnigent.server._elicitation_registry import _harness_pre_resolved_elicitations

        try:
            await original(session_id, data, *args, **kwargs)
        finally:
            _harness_pre_resolved_elicitations.pop(elicitation_id, None)

    return _resolve_elicitation
