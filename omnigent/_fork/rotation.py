"""Retire a runner that finished its turn on a superseded connection or key."""

from functools import wraps
from typing import Any
from weakref import WeakValueDictionary

from omnigent._fork.patches import Patch, register

# By root: a second message waits for the runner that the first one starts.
_replacing: WeakValueDictionary[str, Any] = WeakValueDictionary()


async def _retire_runner(module: Any, conv: Any, app_state: Any, conversation_store: Any) -> bool:
    """End the superseded runner of *conv*; ``False`` while a turn runs in it."""
    import asyncio

    from omnigent.server.connection_session_sweep import (
        STALE_RUNNER_LABEL,
        _end_runner,
        runner_rests,
    )

    if not await runner_rests(conv, conversation_store):
        module._logger.info(
            "session %s keeps its runner on a superseded connection: a turn runs in it",
            conv.id,
        )
        return False
    # Unpin first so even a reconnecting tunnel cannot take the next turn.
    try:
        await asyncio.to_thread(conversation_store.clear_runner_id, conv.id, expected_binding=conv)
    except ValueError:
        return True  # Another dispatch replaced the binding. Reload it.
    await _end_runner(conv, app_state.host_registry)
    await asyncio.to_thread(
        conversation_store.replace_label_if,
        conv.id,
        STALE_RUNNER_LABEL,
        expected=conv.runner_id,
        value=None,
    )
    return True


def _rotate_before_dispatch(original: Any, module: Any) -> Any:
    @wraps(original)
    async def wake(*, session_id, conv, app_state, conversation_store, **kwargs):
        import asyncio

        from omnigent.server.connection_session_sweep import STALE_RUNNER_LABEL

        if await original(
            session_id=session_id,
            conv=conv,
            app_state=app_state,
            conversation_store=conversation_store,
            **kwargs,
        ):
            return True
        stale = conv.labels.get(STALE_RUNNER_LABEL)
        if not stale:
            return False
        if stale == conv.runner_id:
            return await _retire_runner(module, conv, app_state, conversation_store)
        await asyncio.to_thread(
            conversation_store.replace_label_if,
            session_id,
            STALE_RUNNER_LABEL,
            expected=stale,
            value=None,
        )
        return False

    return wake


async def _rotate_root(
    module: Any, conv: Any, app_state: Any, conversation_store: Any, runner_router: Any
) -> None:
    """Start a new runner for the root of the sub-agent *conv* when theirs is superseded.

    The mark is on the root, whose own next message would replace the runner.
    """
    import asyncio

    from omnigent.server.connection_session_sweep import STALE_RUNNER_LABEL

    root = await asyncio.to_thread(conversation_store.get_conversation, conv.root_conversation_id)
    if root is None or not root.runner_id or root.labels.get(STALE_RUNNER_LABEL) != root.runner_id:
        return
    if (
        conv.runner_id != root.runner_id
        and await module._get_runner_client(conv.id, runner_router, conversation=conv) is not None
    ):
        return  # It has a runner of its own.
    if not await _retire_runner(module, root, app_state, conversation_store):
        return
    root = await asyncio.to_thread(conversation_store.get_conversation, root.id)
    client, root = await module.ensure_runner_connected(
        session_id=root.id,
        conv=root,
        app_state=app_state,
        conversation_store=conversation_store,
        runner_router=runner_router,
    )
    if client is not None:
        # The caller moves it to the root's runner, also while the old one still answers.
        conv.runner_id = None
        # Only a set-up session has an inbox, and the sub-agent's result needs its parent's.
        await module._ensure_runner_session_initialized(
            root.id,
            root,
            client,
            conversation_store,
            initializer=getattr(app_state, "runner_session_initializer", None),
            suppress_recovery_turn=True,
            trigger="connection_rotation",
        )


def _rotate_for_sub_agent(original: Any, module: Any) -> Any:
    """Run after the policies let a message through, the one step that only messages take."""

    @wraps(original)
    async def evaluate(
        request, session_id, conv, body, conversation_store, agent_store, runner_router, **kwargs
    ):
        import asyncio

        from omnigent.harness_plugins import is_parent_owned_subagent_labels

        verdict = await original(
            request,
            session_id,
            conv,
            body,
            conversation_store,
            agent_store,
            runner_router,
            **kwargs,
        )
        if (
            verdict is None
            and request is not None
            and conv.kind == "sub_agent"
            # A part of its parent's own process, such as a Codex thread, would end with it.
            and not is_parent_owned_subagent_labels(conv.labels)
        ):
            try:
                async with _replacing.setdefault(conv.root_conversation_id, asyncio.Lock()):
                    await _rotate_root(
                        module, conv, request.app.state, conversation_store, runner_router
                    )
            except Exception:
                # The caller would call it a refusal by a policy. Without a runner it says so.
                module._logger.warning(
                    "Could not replace the runner of the root of session %s",
                    session_id,
                    exc_info=True,
                )
        return verdict

    return evaluate


_ROUTES = "omnigent.server.routes.sessions.routes_events"
register(
    Patch(
        _ROUTES,
        "_maybe_wake_stale_resumable_managed_sandbox",
        _rotate_before_dispatch,
        "186df9d2ab1b89c3",
        "Relaunch idle sessions that finished a turn on an old managed key.",
    )
)
register(
    Patch(
        _ROUTES,
        "_evaluate_input_policy",
        _rotate_for_sub_agent,
        "53ed2f4bdc9bf817",
        "Relaunch the root's idle runner on an old managed key for a sub-agent's message.",
    )
)
