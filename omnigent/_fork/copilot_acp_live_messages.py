"""Messages that a person sends while an ACP agent works on a turn.

An agent that can take them says so when it starts, as Copilot's CLI does since 1.0.125. The
message then joins the running turn, whose prompt answers once for both. What the agent does not
take stays with the runner, which sends it as the next turn.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.inner.acp_executor import AcpExecutor
    from omnigent.inner.executor import EnqueuedContent

_EXECUTOR = "omnigent.inner.acp_executor"
_STEER = "_session/steering"
# Another agent could start a turn of its own when none runs, which nobody would read.
_NEVER_START_A_TURN = {"steering": {"idleBehavior": "promptRequired"}}
_ANSWER_S = 30.0
# Executor attribute: the turn during which a message was left for the next one. One task passes
# on all messages of a turn, also those that come before its prompt is out, so it is the turn.
_WAITS_ATTR = "_omnigent_message_waits_in"


def _takes_messages(executor: AcpExecutor) -> bool:
    """Whether the agent can take a message now: it said so, and works on a prompt."""
    from omnigent._fork.copilot_live_messages import person_is_asked

    meta = executor._auth_advertisement.get("_meta")
    steering = meta.get("steering") if isinstance(meta, dict) else None
    return (
        isinstance(steering, dict)
        and steering.get("supported") is True
        and executor._active_prompt_request_id in executor._pending
        # A stop ends the turn, and the message is for what comes after it.
        and executor._cancel_grace_deadline is None
        and not person_is_asked()
    )


def _plain_text(executor: AcpExecutor, content: EnqueuedContent) -> str:
    """The message as text; empty when it has more than text and files, or is a command."""
    from omnigent._fork.copilot_modes import starts_with_slash

    if isinstance(content, str):
        text = content
    elif all(block.get("type") in ("input_text", "text", "input_file") for block in content):
        text = executor._text_from_blocks(list(content))
    else:
        return ""
    # An agent runs commands only at the start of a turn.
    return "" if starts_with_slash(text) else text.strip()


async def _send_live(executor: AcpExecutor, content: EnqueuedContent) -> bool:
    from omnigent.inner.executor import InjectionDeliveryAmbiguous

    text = _plain_text(executor, content)
    if not text or not _takes_messages(executor):
        return False
    params = {
        "sessionId": executor._session_id,
        "prompt": [{"type": "text", "text": text}],
        "_meta": _NEVER_START_A_TURN,
    }
    try:
        answer = await executor._rpc(_STEER, params, timeout=_ANSWER_S)
    except EOFError:
        # The agent is gone, and its successor gets the message with the next turn.
        return False
    except TimeoutError as exc:
        raise InjectionDeliveryAmbiguous("the ACP agent did not confirm it") from exc
    result = answer.get("result")
    return isinstance(result, dict) and result.get("outcome") == "injected"


def _enqueue(original: object, module: Any) -> Callable[..., Awaitable[bool]]:
    import asyncio

    async def enqueue_session_message(
        self: AcpExecutor, session_key: str, content: EnqueuedContent
    ) -> bool:
        """Send a message into the running turn; ``False`` leaves it for the next one.

        Behind a message that waits for the next turn, every later one waits too.
        """
        turn = asyncio.current_task()
        if getattr(self, _WAITS_ATTR, None) is not turn and await _send_live(self, content):
            return True
        setattr(self, _WAITS_ATTR, turn)
        return False

    return enqueue_session_message


def _supports(original: object, module: Any) -> Callable[[AcpExecutor], bool]:
    return _takes_messages


def _keeps_blocks(original: object, module: Any) -> Callable[[AcpExecutor], bool]:
    """Show a message during a turn with its images and notices, which would be lost unseen.

    The input of a turn itself is read before its prompt is out, and stays as it is.
    """
    import asyncio

    def preserves_message_content_blocks(self: AcpExecutor) -> bool:
        takes = _takes_messages(self)
        if not takes:
            # This message waits, and one with only an image does not even reach the method above.
            setattr(self, _WAITS_ATTR, asyncio.current_task())
        return takes

    return preserves_message_content_blocks


def _name_the_turn(original: Callable[..., Awaitable[None]], module: Any) -> Any:
    from omnigent._fork.copilot_live_messages import running_turn

    @functools.wraps(original)
    async def watch(self: Any, ctx: Any, executor: Any) -> None:
        running_turn.set(ctx)  # the task is this turn's own
        await original(self, ctx, executor)

    return watch


register(
    Patch(
        "omnigent.runtime.harnesses._executor_adapter",
        "ExecutorAdapter._watch_injections",
        _name_the_turn,
        "ceea6b8d28de2bb1",
        "a message waits for the next turn while Copilot's turn waits for a person",
    )
)
for _name, _factory, _reason in (
    ("enqueue_session_message", _enqueue, "send a message into the running turn"),
    ("supports_live_message_queue", _supports, "say that a message can join the running turn"),
    ("preserves_message_content_blocks", _keeps_blocks, "leave an image for the next turn"),
):
    register(Patch(_EXECUTOR, f"AcpExecutor.{_name}", _factory, None, _reason, create=True))
