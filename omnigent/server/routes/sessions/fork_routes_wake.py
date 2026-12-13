"""Wake a sleeping session's runner without sending a message."""

from __future__ import annotations

import asyncio
import functools
import inspect
from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.runner.routing import RunnerRouter
from omnigent.server.auth import LEVEL_EDIT, AuthProvider
from omnigent.server.routes._auth_helpers import get_user_id, require_access_and_level
from omnigent.server.routes._sessions import orchestration
from omnigent.stores import ConversationStore
from omnigent.stores.permission_store import PermissionStore

# Sessions whose wake is in flight on this replica; a repeat call does nothing.
# custom-lint: disable-next=workspace-scoped-cache -- set of session ids, not workspace data
_waking: set[str] = set()


class WakeRunnerResponse(BaseModel):
    """Outcome of a wake request."""

    status: Literal["online", "launching"]


def register_wake_routes(
    router: APIRouter,
    *,
    conversation_store: ConversationStore,
    runner_router: RunnerRouter | None,
    auth_provider: AuthProvider | None = None,
    permission_store: PermissionStore | None = None,
) -> None:
    """Register the wake endpoint on the sessions router."""

    @router.post(
        "/sessions/{session_id}/runner/wake",
        status_code=202,
        response_model=WakeRunnerResponse,
    )
    async def wake_session_runner(request: Request, session_id: str) -> WakeRunnerResponse:
        """Launch (or relaunch) the session's runner, as sending a message would.

        Requires session edit access, like sending a message. Returns ``online`` when a
        runner is already connected and ``launching`` when another wake is in flight.
        Refuses an archived session with 409; a host or sandbox that cannot start the
        runner surfaces the same 503 as a message would.
        """
        access = await require_access_and_level(
            get_user_id(request, auth_provider),
            session_id,
            LEVEL_EDIT,
            permission_store,
            conversation_store,
        )
        conv = access.conversation or await asyncio.to_thread(
            conversation_store.get_conversation, session_id
        )
        if conv is None:
            raise OmnigentError(f"Session {session_id} not found", code=ErrorCode.NOT_FOUND)
        activity = await asyncio.to_thread(conversation_store.get_session_activity, [session_id])
        row = activity.get(session_id)
        if row is not None and row.archived:
            raise OmnigentError(
                "Archived sessions cannot be woken; unarchive the session first.",
                code=ErrorCode.CONFLICT,
            )
        if session_id in _waking:
            return WakeRunnerResponse(status="launching")
        _waking.add(session_id)
        try:
            runner_client, _ = await orchestration.ensure_runner_connected(
                session_id=session_id,
                conv=conv,
                app_state=request.app.state,
                conversation_store=conversation_store,
                runner_router=runner_router or orchestration.get_server_runner_router(),
                request=request,
            )
        finally:
            _waking.discard(session_id)
        if runner_client is None:
            raise OmnigentError(
                "The session's runner could not be started: its host is offline.",
                code=ErrorCode.RUNNER_UNAVAILABLE,
            )
        return WakeRunnerResponse(status="online")


def wrap_create_sessions_router(original: Callable[..., APIRouter]) -> Callable[..., APIRouter]:
    """Wrap ``create_sessions_router`` so its router also carries the wake route."""
    signature = inspect.signature(original)

    @functools.wraps(original)
    def create_sessions_router(*args: Any, **kwargs: Any) -> APIRouter:
        router = original(*args, **kwargs)
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        register_wake_routes(
            router,
            conversation_store=bound.arguments["conversation_store"],
            runner_router=bound.arguments["runner_router"],
            auth_provider=bound.arguments["auth_provider"],
            permission_store=bound.arguments["permission_store"],
        )
        return router

    return create_sessions_router
