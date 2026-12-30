"""Messages that a person sends while GitHub Copilot's SDK works on a turn.

Copilot takes such a message up in the running turn, or in a run of its own right behind it when
the turn was nearly over. Only an open turn passes Copilot's events on, so the turn stays open
until each message has its answer.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from copilot.session import Attachment

    from omnigent.runtime.harnesses._scaffold import TurnContext

# Set in the task that passes a turn's messages on, for each form of Copilot.
running_turn: ContextVar[TurnContext | None] = ContextVar("omnigent_running_turn", default=None)

logger = logging.getLogger("omnigent.inner.copilot_executor")

_LOOK_S = 1.0
_SEND_S = 30.0
# How long a message that Copilot accepted may stay untouched once the turn has ended.
_TAKE_UP_S = 30.0
_NOT_ANSWERED = (
    "GitHub Copilot did not say that it took up the message you sent while it worked. If its "
    "answer is missing, send the message again."
)


def person_is_asked() -> bool:
    """Whether the running turn waits for a person: at a card, or for a policy that may ask.

    The runner keeps a message back only for the cards of its own.
    """
    turn = running_turn.get()
    return turn is not None and turn._pending_human_waits > 0


class LiveMessages:
    """The messages sent to one running turn of an SDK session."""

    def __init__(self, session: Any, in_autopilot: Callable[[], bool]) -> None:  # type: ignore[explicit-any]
        self.session = session
        self._in_autopilot = in_autopilot
        self._sending = 0
        # Copilot accepted a message and never named it again, so no answer can be told to be its.
        self.untraceable = False
        self._accepted: set[str] = set()
        self._taken_up: set[str] = set()
        self._answered: set[str] = set()
        self._failed = False
        self._changed = asyncio.Event()
        self.close: Callable[[], None] = session.on(self._note)

    def _note(self, event: Any) -> None:  # type: ignore[explicit-any]
        from omnigent.inner.copilot_executor import _event_data

        if getattr(event, "agent_id", None):  # a sub-agent's
            return
        kind = str(getattr(event, "type", "")).rpartition(".")[2]
        if kind == "USER_MESSAGE":
            self._taken_up.add(str(_event_data(event).get("messageId")))
        elif (
            # While a background shell runs, the session is not idle, only the assistant is.
            # Autopilot is idle between its steps too, and reports its end.
            (kind == "ASSISTANT_IDLE" and not self._in_autopilot())
            or (kind == "SESSION_IDLE" and _event_data(event).get("mode") != "autopilot")
            or kind == "SESSION_AUTOPILOT_STOPPED"
        ):
            self._answered |= self._taken_up
        elif kind == "SESSION_ERROR":
            self._failed = True
        self._changed.set()

    async def send(self, prompt: str, attachments: list[Attachment]) -> bool:
        """Send a message into the turn; ``False`` when Copilot refuses it.

        :raises InjectionDeliveryAmbiguous: Copilot may have the message, but did not say so.
        """
        from copilot import JsonRpcError

        from omnigent.inner.executor import InjectionDeliveryAmbiguous

        options: dict[str, Any] = {"attachments": attachments} if attachments else {}  # type: ignore[explicit-any]
        self._sending += 1
        try:
            async with asyncio.timeout(_SEND_S):
                message_id = await self.session.send(prompt, mode="immediate", **options)
        except JsonRpcError as exc:
            logger.info("GitHub Copilot refused a message during a turn: %s", exc)
            return False
        except Exception as exc:
            raise InjectionDeliveryAmbiguous("GitHub Copilot did not confirm it") from exc
        finally:
            self._sending -= 1
            self._changed.set()
        self._accepted.add(str(message_id))
        return True

    async def answered(self, is_open: Callable[[], bool]) -> bool:
        """Wait, once the turn's own prompt is answered, until each message is too.

        :param is_open: Whether the session still runs; a stop by the person closes it.
        :returns: ``False`` when Copilot reported an error before it had answered each one.
        :raises RuntimeError: Copilot did not take a message up.
        """
        give_up = time.monotonic() + _TAKE_UP_S
        while (self._sending or self._accepted - self._answered) and not self._failed:
            if not is_open():
                raise RuntimeError("Session aborted before response completed")
            untouched = self._accepted - self._taken_up
            if untouched and not self._sending and time.monotonic() > give_up:
                self.untraceable = True
                raise RuntimeError(_NOT_ANSWERED)
            self._changed.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), timeout=_LOOK_S)
        return not self._accepted - self._answered
