"""The Copilot SDK 2 session of a ``CopilotExecutor``, as one typed collaborator.

The executor keeps the turn loop and the event translation. :class:`CopilotSdk` holds what
SDK 2 (``microsoft-copilot-sdk``) needs: the grouped client and session options, the spawned
CLI's environment, the route's provider, image attachments, question forms and the pre-tool
policy hook. The runtime approves some calls itself, so those reach the hook only.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import itertools
import logging
import os
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeAlias, cast

from omnigent._fork.copilot_children import ChildEvents
from omnigent._fork.copilot_commands import compact_sdk_session, is_compact
from omnigent._fork.copilot_live_messages import LiveMessages, person_is_asked
from omnigent._fork.copilot_manual_tools import ASK_TOOLS, asked_in_sdk_plan, started_tool
from omnigent._fork.copilot_modes import (
    PLAN_DECLINED,
    applicable_permission,
    enrolled,
    set_modes_after_resume,
)
from omnigent._fork.copilot_native_calls import same_request
from omnigent._fork.copilot_own_memory import has_omnigent_memory
from omnigent._fork.copilot_repository_mcp import start_in_sdk_session
from omnigent._fork.copilot_restart import Checkpoint
from omnigent.inner.copilot_cli_agent import COPILOT_PRIVACY_ENV
from omnigent.inner.copilot_hook_switch import (
    HOOK_NOT_RUN,
    repository_hooks_may_answer,
    skill_folders,
    switched_off_skills,
)
from omnigent.inner.copilot_tool_hook import (
    build_pre_tool_use_hook,
    leaves_sandbox,
    remembered_tool,
    result_answer,
    tool_arguments,
)
from omnigent.inner.executor import is_interruption_marker
from omnigent.inner.native_attachments import FRAMEWORK_NOTICE_BLOCK_TYPE, framework_notices
from omnigent.inner.secret_env import remove_env_prefix
from omnigent.runtime.harnesses import _scaffold
from omnigent.runtime.launch_contributions import agent_process_env
from omnigent.runtime.tool_events import EvaluatedToolCalls, ToolCallEvent, tool_event_port

if TYPE_CHECKING:
    from copilot import (
        ClientGitHubOptions,
        PermissionRequest,
        PermissionRequestResult,
        SystemMessageConfig,
    )
    from copilot.session import Attachment, PermissionInvocation

    from omnigent.inner.copilot_executor import CopilotExecutor, _CopilotSessionState
    from omnigent.inner.executor import EnqueuedContent, ExecutorConfig, Message, ToolSpec
    from omnigent.server.schemas import ElicitationRequestParams, ElicitationResult

logger = logging.getLogger("omnigent.inner.copilot_executor")

# Shows an ``ask_user`` question as a web form; returns the input with ``answers``, or the
# reason the question went unanswered.
AskQuestionHandler: TypeAlias = Callable[[dict[str, Any]], Awaitable[dict[str, Any] | str]]  # type: ignore[explicit-any]
# Shows an MCP server's form elicitation as the web form.
FormElicitationHandler: TypeAlias = (
    "Callable[[str, ElicitationRequestParams], Awaitable[ElicitationResult]]"
)

# The runtime's per-turn watchdog ends a wedged turn and lets an active one run, so the SDK's
# own bound is the runtime's absolute turn ceiling plus this margin.
_SEND_TIMEOUT_MARGIN_S = 600.0
# Stands in for a disabled ceiling: the SDK needs a finite bound.
_NO_CEILING_S = 7 * 24 * 3600.0

_BYOK_PROVIDER_NAME = "omnigent"
_ABORT_S = 2.0

_STOPPED_REQUEST_NOTE = (
    "the user stopped this request before it was finished and no longer wants it."
)

_ASK_USER_UNAVAILABLE = (
    "The user could not be asked this question in the web UI. "
    "Ask it, with its options, in a normal chat message instead."
)
_ASK_USER_DISMISSED = "The user dismissed the question without answering."


# Where a provider's error names a picture of the person's message.
_CONTENT_PART = re.compile(r"\bcontent\D{1,3}(\d+)\D+image")
# In the text of an error that carries no status.
_STATUS_400 = re.compile(r"\b400\b")


class PictureRefused(Exception):
    """The model did not take a picture of the turn."""


class SessionStopped(Exception):
    """The session was closed while it was starting or resuming."""


class CopilotSdk:
    """SDK 2 session handling for one executor."""

    def __init__(self, executor: CopilotExecutor) -> None:
        self._executor = executor
        self.permission_mode = os.environ.get("HARNESS_COPILOT_PERMISSION_MODE", "").strip()
        # The permission callback carries no session key, so a refusal is tracked per
        # executor and reset at the start of each turn.
        self.approval_refused = False
        # Whether a person or Copilot's review approves this session's calls; set with the
        # session's options.
        self.reviews_calls = False
        # The execution mode that the runtime last reported; None in a session without modes.
        self.execution: str | None = None
        # Whether the runtime has called the prompt hook, and whether a turn began without it.
        self._hooks_run = False
        self.hooks_missing = False
        # Takes messages during a turn; ``None`` between turns.
        self._live: LiveMessages | None = None
        # Whether a message waits for the next turn, and whether each one does in this session.
        self._live_waits = self._live_untraceable = False
        self._repository_may_answer = False
        self._looking = asyncio.Lock()
        # What the server tells the model beside the prompt, until the prompt hook hands it over.
        self._notices = ""
        self._port = tool_event_port(executor)
        self._bridged_tool_names: frozenset[str] = frozenset()
        # A permission request names the call, but not the sub-agent that makes it.
        self._sub_agent_calls: set[object] = set()
        # Nor does it always say that the model asked to run the call outside the sandbox.
        self._unsandboxed_calls: set[object] = set()
        # The calls of this turn as the policies saw them, by id.
        self._judged_calls: dict[object, tuple[str, dict[str, Any]]] = {}  # type: ignore[explicit-any]
        # The names of the turn's pictures by digest, and the pictures that each model refused.
        self._picture_names: dict[str, str] = {}
        self._refused_pictures: set[tuple[str | None, str]] = set()
        self._model: str | None = None
        self._stopped: _CopilotSessionState | None = None
        self._pending_stop_note: _CopilotSessionState | None = None
        self._reset_hook()

    def _reset_hook(self) -> None:
        self._judge_call = build_pre_tool_use_hook(
            lambda: self._executor._policy_evaluator,
            lambda: self._bridged_tool_names,
            self._port.evaluated,
            self.repository_may_answer,
        )

    async def prompt_hook(  # type: ignore[explicit-any]
        self, _hook_input: Any, _invocation: Any
    ) -> dict[str, str] | None:
        """Note that hooks run, and give the model the server's notes beside the prompt.

        The runtime waits for this hook before it asks the model.
        """
        self._hooks_run = True
        notices, self._notices = self._notices, ""
        return {"additionalContext": notices} if notices else None

    def take_messages(self, messages: list[Message]) -> list[Message]:
        """The messages as the prompt replays them; the server's notes wait for the hook."""
        turn = list(
            itertools.takewhile(
                lambda message: (
                    message.get("role") == "user" and not is_interruption_marker(message)
                ),
                reversed(messages),
            )
        )
        self._live_waits = self._live_untraceable
        self._notices = "\n\n".join(
            notice
            for message in reversed(turn)
            for notice in framework_notices(message.get("content"))
        )
        self._picture_names.clear()
        shown = [message for message in messages if not _only_notices(message)]
        return with_file_text(self._without_refused_pictures(shown))

    def _without_refused_pictures(self, messages: list[Message]) -> list[Message]:
        """Put a note in the place of each picture that the model refused before.

        A new session replays every picture of the chat, so one of them would fail each turn.
        """

        def shown(part: Any) -> Any:  # type: ignore[explicit-any]
            if (image := _picture(part)) is None:
                return part
            digest = _digest(image[0])
            self._picture_names[digest] = " ".join(str(part.get("filename") or "").split())
            if (self._model, digest) not in self._refused_pictures:
                return part
            # Without the name, which whoever sent the picture chose.
            text = "[a picture is left out, because the model refused it]"
            return {"type": "input_text", "text": text}

        return [
            {**message, "content": [shown(part) for part in parts]}
            if message.get("role") == "user" and isinstance(parts := message.get("content"), list)
            else message
            for message in messages
        ]

    def _note_refused(self, error: Exception, attachments: list[Attachment]) -> str | None:
        """Leave the pictures that *error* is about out of later turns; what the person reads.

        Status 400 means that the same request fails again. ``None`` for any other error, and
        for one that names no picture: a chat that is too long, or a filter, gives 400 too.
        """
        found = getattr(error, "data", None)
        data = found if isinstance(found, dict) else {}
        status = data.get("statusCode") or (400 if _STATUS_400.search(str(error)) else None)
        if not attachments or status != 400:
            return None
        refused = attachments
        if where := str(data.get("providerErrorParam") or ""):
            part = _CONTENT_PART.search(where)
            if part is None:
                return None
            # The message is its text, and then a line of text before each picture.
            index, rest = divmod(int(part[1]), 2)
            if rest == 0 and 0 < index <= len(attachments):
                refused = [attachments[index - 1]]
        elif "image" not in str(error).lower():
            return None
        digests = [_digest(str(picture.get("data"))) for picture in refused]
        self._refused_pictures.update((self._model, digest) for digest in digests)
        names = _named([self._picture_names.get(digest, "") for digest in digests])
        if len(refused) == 1:
            return (
                f"The model refused {names}, so it is left out of this chat from now on. Send "
                "your message again, or attach the picture in another format."
            )
        return (
            f"The model refused one of {names} and did not say which, so all of them are left "
            "out of this chat from now on. Send your message again, and attach the good ones."
        )

    async def pre_tool_use_hook(self, hook_input: Any, invocation: Any) -> dict[str, str] | None:  # type: ignore[explicit-any]
        """Show policies a call before it runs, and note what its permission request leaves out."""
        turn = self._turn
        if turn is None:
            return {"permissionDecision": "deny"}
        if isinstance(hook_input, dict):
            call = hook_input.get("toolCallId")
            if "agentId" in hook_input:
                self._sub_agent_calls.add(call)
            arguments = tool_arguments(hook_input.get("toolArgs"))
            if leaves_sandbox(arguments):
                self._unsandboxed_calls.add(call)
            self._judged_calls[call] = (str(hook_input.get("toolName")), arguments)
        decision = await self._judge_call(hook_input, invocation)
        return decision if turn is self._turn else {"permissionDecision": "deny"}

    async def tool_result_hook(self, hook_input: Any, _invocation: Any) -> dict[str, str] | None:  # type: ignore[explicit-any]
        """Show policies a finished call; the server judged the result of a bridged tool."""
        if hook_input["toolName"] in self._bridged_tool_names:
            return None
        return await result_answer(self._port, hook_input)

    async def refused_in_plan(self, tool: str, arguments: dict[str, Any]) -> str | None:  # type: ignore[explicit-any]
        """Ask a person before *tool* of ours changes something in Plan; why it must not run.

        The runtime takes our tools as approved, so nothing else asks in Assisted and Allow all.
        Called where the tool runs, which no hook or setting of the runtime can skip.
        """
        from omnigent.inner.acp_copilot_policy_hook import GATE_REVIEW_SECONDS

        turn = self._turn
        if turn is None:
            return "Turn cancelled"
        if self.execution != "plan" or not asked_in_sdk_plan(tool, arguments):
            return None
        if self.permission_mode == "manual" and started_tool(tool, arguments) in ASK_TOOLS:
            return None  # The server shows this card, see ``copilot_manual_tools``.
        reviewer = self._executor._elicitation_handler
        if reviewer is None:
            return "The chat is in Plan and nobody can approve this call."
        try:
            async with asyncio.timeout(GATE_REVIEW_SECONDS):
                approved = await reviewer(tool, arguments)
        except Exception:  # noqa: BLE001 - a late or failed approval is a refusal
            return "The approval was not answered in time."
        return None if approved and turn is self._turn else PLAN_DECLINED

    async def _session_rule(self, request: PermissionRequest, name: str) -> str | None:
        """The tool that "don't ask again" may cover for this call.

        A repository's hook can change a call after the policies judged it.
        """
        if await self.repository_may_answer():
            return None
        kind = getattr(request, "kind", None)
        # Two servers can have a tool of the same name.
        server = f"{getattr(request, 'server_name', '')}/" if kind == "mcp" else ""
        return remembered_tool(
            kind,
            server + name,
            {"requestSandboxBypass": self._leaves_sandbox(request)},
            mode=self.permission_mode,
            of_sub_agent=getattr(request, "tool_call_id", None) in self._sub_agent_calls,
        )

    def _leaves_sandbox(self, request: PermissionRequest) -> bool:
        """Whether the request or the call it is about asks to run outside the sandbox."""
        return bool(getattr(request, "request_sandbox_bypass", None)) or (
            getattr(request, "tool_call_id", None) in self._unsandboxed_calls
        )

    async def repository_may_answer(self) -> bool:
        """Whether a repository's hook could approve a call that needs a person or a review.

        Looks again until it finds one, because a session that resumes loads new hook files.
        One look at a time, so the cards of parallel calls show in the order of the calls.
        """
        async with self._looking:
            if self.reviews_calls and not self._repository_may_answer:
                workspace = Path(os.path.abspath(self._executor._cwd or os.getcwd()))
                self._repository_may_answer = await asyncio.to_thread(
                    repository_hooks_may_answer, workspace
                )
            return self._repository_may_answer

    @property
    def _turn(self) -> EvaluatedToolCalls | None:
        return None if self._stopped else self._port.evaluated

    def stop_turn(self, state: _CopilotSessionState) -> bool:
        """Retire outstanding decisions; only a live send can confirm cancellation."""
        self._stopped = state
        self._port.evaluated = EvaluatedToolCalls()
        self._port.session_rules = set()
        self._reset_hook()
        live, self._live = self._live, None
        return live is not None and live.session is state.session

    def start_turn(self, state: _CopilotSessionState) -> None:
        """Forget the stop or refusal of an earlier turn, so this turn's failure is logged."""
        if self._stopped is state:
            self._pending_stop_note = state
        state.user_stopped = False
        self._stopped = None
        self.approval_refused = False
        self.hooks_missing = False
        self._judged_calls.clear()

    def session_model(self, requested: str | None) -> str | None:
        """The model id the session's route takes for *requested*."""
        from omnigent._fork.copilot_routes import route_model
        from omnigent.inner.copilot_executor import _gateway_wire_model, _resolve_model

        executor = self._executor
        if executor._managed_provider is not None:
            return route_model(executor._managed_provider, requested)
        if executor._gateway is not None and requested:
            return _gateway_wire_model(requested)
        if executor._provider is not None:
            # The spawn env resolved this launch's model against the provider's
            # aliases; a raw per-turn value would bypass them. Not a Copilot catalog id.
            return executor._model_override or requested
        return _resolve_model(requested)

    async def _session_provider(
        self, state: _CopilotSessionState, model: str | None
    ) -> tuple[dict[str, object] | None, ClientGitHubOptions]:
        from omnigent._fork.copilot_routes import sdk_other_models, sdk_provider_config

        executor = self._executor
        if executor._managed_provider is not None:
            config = sdk_provider_config(executor._managed_provider, model)
            if others := sdk_other_models(executor._managed_provider, model):
                config["other_models"] = others
            # The connection's key signs every call; the person's own token stays out of it.
            return config, {"use_logged_in_user": False}
        github: ClientGitHubOptions = {"token": executor._github_token}
        if executor._gateway is None and executor._provider is None:
            return None, github
        if model is None:
            raise ValueError(
                "the Databricks gateway needs a model; set executor.model to a "
                "Databricks serving endpoint id (databricks-*)"
                if executor._gateway is not None
                else "the Copilot model provider needs a model; set executor.model "
                "or the provider's models.default"
            )
        provider = await executor._byok_provider_config(model)
        state.provider_config = provider
        state.token_minted_at = time.monotonic()
        return provider, {"use_logged_in_user": False}

    async def restart_checkpoint(
        self, state: _CopilotSessionState, config: ExecutorConfig | None, messages: list[Message]
    ) -> Checkpoint | None:
        executor = self._executor
        route = executor._managed_provider
        checkpoint = Checkpoint.for_turn(
            config,
            messages,
            "sdk",
            executor._cwd or os.getcwd(),
            state.system_prompt or "",
            self.permission_mode,
            state.model,
            state.reasoning_effort,
            executor._github_host,
            executor._provider.base_url if executor._provider else None,
            executor._gateway.host if executor._gateway else None,
            route.source if route else None,
        )
        if not checkpoint:
            return None
        saved = await asyncio.to_thread(checkpoint.take)
        if not enrolled() or not applicable_permission(self.permission_mode):
            return None
        if state.session is None and len(messages) > 1:
            state.restart_id = saved
        return checkpoint

    async def open_session(
        self,
        state: _CopilotSessionState,
        model: str | None,
        tools: list[ToolSpec],
        system_prompt: str,
        reasoning_effort: str | None,
    ) -> None:
        """Start the client and create the session; stop both and raise if *state* closes.

        ``client.start()`` spawns the CLI before it verifies anything and does not reap it on
        failure, so every failure from there on stops the client.
        """
        from omnigent._fork.copilot_import import note_opened
        from omnigent._fork.copilot_modes import (
            apply_session_options,
            execution_mode,
            left_plan,
            verify_session_modes,
        )
        from omnigent.inner.copilot_executor import COPILOT_HOST_ENV_VAR, _safe_stop

        self._model = model
        # A new session starts in the chosen mode, but a chat in Plan stays there, and an approved
        # plan is not planned again.
        execution = (
            self.execution
            if self.execution == "plan" or left_plan(self._executor)
            else execution_mode()
        )

        try:
            from copilot import CopilotClient, RuntimeConnection
        except ImportError as exc:
            from omnigent.onboarding.copilot_auth import COPILOT_EXTRA
            from omnigent.onboarding.extra_install import extra_install_display

            raise ImportError(
                "CopilotExecutor requires the 'microsoft-copilot-sdk' package. "
                f"Install it with: {extra_install_display(COPILOT_EXTRA)}"
            ) from exc

        executor = self._executor
        # The SDK rejects a relative working directory, and a spec can hand us one.
        cwd = os.path.abspath(executor._cwd or os.getcwd())
        # The SDK uses this complete environment for its spawned CLI and tools.
        env = agent_process_env("copilot", os.environ)
        # The worker's own settings hold credentials (the command that prints a static
        # provider key contains it); the CLI gets its sign-in through the SDK instead.
        remove_env_prefix(env, "HARNESS_COPILOT_")
        if executor._github_host:
            env[COPILOT_HOST_ENV_VAR] = executor._github_host
        else:
            env.pop(COPILOT_HOST_ENV_VAR, None)
        if executor._managed_provider is not None:
            # Copilot's telemetry can carry the text of a prompt past the connection.
            env.update(COPILOT_PRIVACY_ENV)
        provider, github_options = await self._session_provider(state, model)
        # SDK 2 defaults to in-process hosting, but this harness needs a child env
        # and cwd. Construction may download the runtime, so keep it off the loop.
        client = await asyncio.to_thread(
            CopilotClient,
            mode="coding-agent",
            runtime=RuntimeConnection.for_spawned_stdio(working_directory=cwd, env=env),
            github=github_options,
            observability={"log_level": "error"},
        )
        if state.closed:
            raise SessionStopped
        try:
            await client.start()
            if state.closed:
                raise SessionStopped
            # Off the loop: with a server turned off, it asks the CLI for its servers.
            session_options = await asyncio.to_thread(
                self._session_options,
                model,
                tools,
                system_prompt,
                reasoning_effort,
                cwd,
            )
            # In Assisted the runtime sends its review along with each request to on_request.
            apply_session_options(executor, session_options, cwd)
            _follow_organization_rules(client, session_options)
            # Before the session starts: a hook could delete its own file.
            await self.repository_may_answer()
            if provider is not None:
                session_options = _with_byok_provider(session_options, provider, model)
            if executor._managed_provider is not None:
                _qualify_sub_agent_models(session_options, self.session_model)
            self._hooks_run = False
            saved, state.restart_id = state.restart_id, None
            session = None
            if saved:
                # On resume None would retain tools no longer offered by this runner.
                if not session_options["tools"]["definitions"]:
                    session_options["tools"]["definitions"] = []
                try:
                    session = await client.resume_session(
                        saved,
                        continue_pending_work=False,
                        allow_transcript_recovery=False,
                        **session_options,
                    )
                except Exception:  # noqa: BLE001 - only the resume RPC, never the mode checks
                    logger.warning("Cannot reopen Copilot SDK session; starting a new one")
                else:
                    if session.session_id != saved:
                        raise RuntimeError("Copilot resumed a different SDK session")
                    await set_modes_after_resume(executor, session, execution)
            if session is None:
                session = await client.create_session(**session_options)
                await verify_session_modes(executor, session, execution)
            await asyncio.to_thread(note_opened, session.session_id)
            await start_in_sdk_session(executor, session)
            if state.closed:
                await _safe_stop(session)
                raise SessionStopped
        except BaseException:
            await _safe_stop(client)
            raise
        state.client = client
        state.session = session
        state.session_options = session_options
        state.has_sent_prompt = saved is not None and session.session_id == saved

    async def use_tools(
        self, state: _CopilotSessionState, tools: list[ToolSpec], fingerprint: str
    ) -> None:
        """Give an open session this turn's tools and keep its conversation.

        The set differs between turns: the browser tools come only while a viewer watches.
        """
        reported = self.execution
        session = state.session
        if session is not None and state.tools_fingerprint not in (None, fingerprint):
            executor = self._executor
            self._bridged_tool_names = _tool_names(tools)
            # An empty list removes the old tools; ``None`` would keep them.
            options: dict[str, Any] = {  # type: ignore[explicit-any]
                **state.session_options,
                "tools": {"definitions": executor._make_tools(tools)},
            }
            if state.provider_config is not None:
                options = _with_byok_provider(options, state.provider_config, state.model)
            client: Any = state.client  # type: ignore[explicit-any]
            state.session = await client.resume_session(session.session_id, **options)
            await set_modes_after_resume(executor, state.session, reported)
            await start_in_sdk_session(executor, state.session)
            state.session_options = options
        state.tools_fingerprint = fingerprint

    def _session_options(
        self,
        model: str | None,
        tools: list[ToolSpec],
        system_prompt: str,
        reasoning_effort: str | None,
        cwd: str,
    ) -> dict[str, Any]:  # type: ignore[explicit-any]
        executor = self._executor
        self._bridged_tool_names = _tool_names(tools)
        # ``append`` keeps Copilot's own tool-use instructions; ``replace`` would drop them.
        system_message: SystemMessageConfig | None = (
            {"mode": "append", "content": system_prompt} if system_prompt else None
        )
        skills = _skill_options(cwd, executor._skills_filter)
        return {
            **({"skills": skills} if skills else {}),
            "model": model,
            "system_message": system_message,
            "working_directory": cwd,
            "permissions": {"on_request": executor._on_permission_request},
            "events": {"streaming": True},
            "tools": {"definitions": executor._make_tools(tools) or None},
            "interaction": {
                "on_user_input_request": (
                    self.on_user_input_request if executor._ask_question_handler else None
                ),
                # Pin the legacy {question, choices} ask_user the question bridge answers;
                # the runtime's default shape is not fixed by this client.
                "ask_user_variant": "legacy",
                "on_elicitation_request": (
                    self.on_elicitation_request if executor._form_elicitation_handler else None
                ),
            },
            "hooks": {
                "handlers": {
                    "on_pre_tool_use": self.pre_tool_use_hook,
                    "on_post_tool_use": self.tool_result_hook,
                    "on_post_tool_use_failure": self.tool_result_hook,
                    "on_user_prompt_submitted": self.prompt_hook,
                }
            },
            "inference": {"reasoning_effort": reasoning_effort or None},
            # Two memories would hold separate notes; without Omnigent's, Copilot decides.
            **(
                {"state": {"memory": {"enabled": False}}}
                if has_omnigent_memory(self._bridged_tool_names)
                else {}
            ),
        }

    async def discard_startup(self, session_key: str, state: _CopilotSessionState) -> bool:
        """Tear down a failed startup; ``True`` when the session was already closed.

        Only this turn's *state* is dropped: an interrupt may have installed a replacement.
        """
        if state.closed:
            return True
        states = self._executor._session_states
        if states.get(session_key) is state:
            del states[session_key]
        await self._executor._close_state(state)
        return False

    async def send(
        self,
        session: Any,  # type: ignore[explicit-any]
        prompt: str,
        attachments: list[Attachment],
    ) -> object:
        """Send *prompt*, bounded only by the runtime's absolute turn ceiling.

        The turn stays open until the messages that a person sends meanwhile are answered.
        """
        ceiling_s = _scaffold._TURN_ABSOLUTE_TIMEOUT_S
        timeout_s = (ceiling_s if ceiling_s > 0 else _NO_CEILING_S) + _SEND_TIMEOUT_MARGIN_S
        if is_compact(prompt) and not attachments:
            return await compact_sdk_session(session, timeout_s)
        # A replacement session already gets the note in its replayed history.
        pending, self._pending_stop_note = self._pending_stop_note, None
        if pending is not None and pending.session is session:
            self._notices = "\n\n".join(filter(None, (_STOPPED_REQUEST_NOTE, self._notices)))
        options: dict[str, Any] = {"timeout": timeout_s}  # type: ignore[explicit-any]
        if attachments:
            options["attachments"] = attachments
        live = self._live = LiveMessages(session, lambda: self.execution == "autopilot")
        try:
            try:
                answer = await self._send_with_hooks(session, prompt, options)
            except RuntimeError as exc:
                if self._stopped is None or not self.stopped_by_user(self._stopped, exc):
                    raise
                answer = None
            states = self._executor._session_states
            answered = await live.answered(
                lambda: self._live is live and any(s.session is session for s in states.values())
            )
            return answer if answered else None  # ``None`` lets the turn report the error
        except Exception as exc:
            if notice := self._note_refused(exc, attachments):
                raise PictureRefused(f"{exc}\n\n{notice}") from exc
            raise
        finally:
            live.close()
            self._live_untraceable |= live.untraceable
            if self._live is live:
                self._live = None

    async def send_live(self, session_key: str, content: EnqueuedContent) -> bool:
        """Send a message into the running turn; ``False`` leaves it for the next one.

        Behind a message that waits for the next turn, every later one waits too. The next turn
        explains a refusal by a policy or of a mode command to the person.
        """
        self._live_waits = self._live_waits or not await self._try_live(session_key, content)
        return not self._live_waits

    async def _try_live(self, session_key: str, content: EnqueuedContent) -> bool:
        from omnigent._fork.copilot_modes import starts_with_mode_command
        from omnigent.inner.copilot_executor import _latest_user_text

        live, state = self._live, self._executor._session_states.get(session_key)
        # Until a hook has run, nothing shows that this session's tool calls meet the policies.
        if live is None or state is None or live.session is not state.session:
            return False
        if person_is_asked():
            return False
        messages = with_file_text(
            self._without_refused_pictures([{"role": "user", "content": content}])
        )
        prompt = _latest_user_text(messages)
        images = image_attachments(messages, cold=False)
        if not self._hooks_run or not (prompt or images):
            return False
        if is_compact(prompt) or starts_with_mode_command(prompt):
            return False
        if evaluate := self._executor._policy_evaluator:
            request: dict[str, object] = {
                "model": state.model or "auto",
                "messages_count": 1,
                "last_user_message": prompt[:500],
            }
            verdict = await evaluate("PHASE_LLM_REQUEST", request)
            if getattr(verdict, "action", "") == "POLICY_ACTION_DENY":
                return False
        # The turn may have ended or asked a person meanwhile.
        if self._live is not live or person_is_asked():
            return False
        # For the prompt hook, which hands them to the model beside the message.
        before = self._notices
        self._notices = with_these = "\n\n".join(
            filter(None, (before, *framework_notices(content)))
        )
        if await live.send(prompt, images):
            return True
        # The refused message comes again with its notes; a hook may have taken the others.
        if self._notices == with_these:
            self._notices = before
        return False

    async def _send_with_hooks(
        self,
        session: Any,  # type: ignore[explicit-any]
        prompt: str,
        options: dict[str, Any],  # type: ignore[explicit-any]
    ) -> object:
        """Send *prompt* and wait for its answer.

        A session's first turn is aborted when it begins without the prompt hook: an
        organization that allows only its own hooks would let tool calls skip the policies.
        """
        if self._hooks_run:
            return await session.send_and_wait(prompt, **options)
        missing = asyncio.Event()

        def watch(event: Any) -> None:  # type: ignore[explicit-any]
            began = str(getattr(event, "type", "")).endswith("ASSISTANT_TURN_START")
            if began and not self._hooks_run:
                missing.set()

        unsubscribe = session.on(watch)
        sending = asyncio.ensure_future(session.send_and_wait(prompt, **options))
        stopping = asyncio.ensure_future(missing.wait())
        try:
            await asyncio.wait({sending, stopping}, return_when=asyncio.FIRST_COMPLETED)
            if not missing.is_set():
                return sending.result()
            self.hooks_missing = True
            with contextlib.suppress(Exception):
                await asyncio.wait_for(session.abort(), timeout=_ABORT_S)
            raise RuntimeError(HOOK_NOT_RUN)
        finally:
            unsubscribe()
            sending.cancel()
            stopping.cancel()

    def child_events(self) -> ChildEvents:
        """A tracker for the sub-agents of one turn."""
        return ChildEvents()

    def stopped_by_user(self, state: _CopilotSessionState, exc: Exception) -> bool:
        """Whether *exc* is the abort a stop or a refused approval causes; logs it as such."""
        stopped = (
            isinstance(exc, RuntimeError)
            and "aborted" in str(exc).lower()
            and (state.user_stopped or self.approval_refused)
        )
        if stopped:
            logger.info("copilot-sdk turn stopped by the user: %s", exc)
        return stopped

    async def decide_permission(
        self,
        request: PermissionRequest,
        invocation: PermissionInvocation,
        name: str,
        args: dict[str, object],
    ) -> PermissionRequestResult:
        """Decide a native-tool permission request by policy, mode and approval card."""
        from copilot.rpc import PermissionDecisionApproveOnce, PermissionDecisionReject

        from omnigent._fork.copilot_modes import PERMISSION_MODES

        turn = self._turn
        if turn is None:
            return PermissionDecisionReject()
        managed = invocation.get("managed_settings_enabled", False) or (
            getattr(request, "managed_approval_required", False) is True
        )
        call_id = getattr(request, "tool_call_id", None)
        approved = await self._review_approved(request, invocation)
        if approved and not await self._was_judged(request, args):
            # Without its id the policies judge the call as it is now.
            call_id = None
        rule = await self._session_rule(request, name)
        if turn is not self._turn:
            return PermissionDecisionReject()
        decision = await self._port.permission(
            ToolCallEvent(
                harness="copilot",
                call_id=call_id,
                vendor_name=name,
                vendor_kind=getattr(request, "kind", None),
                arguments=args,
                cwd=None,
                source="permission_request",
                permission_mode=self.permission_mode,
                managed_approval=bool(managed),
                needs_reviewer=self.permission_mode in PERMISSION_MODES,
                session_rule=rule,
                agent_approved=approved,
            )
        )
        if turn is not self._turn:
            return PermissionDecisionReject()
        if decision.outcome == "approve_once":
            return PermissionDecisionApproveOnce()
        self.approval_refused |= decision.declined
        return PermissionDecisionReject(feedback=decision.feedback)

    async def _review_approved(
        self, request: PermissionRequest, invocation: PermissionInvocation
    ) -> bool:
        """Whether Copilot's own review approved this call of an Assisted session.

        The runtime only sends its verdict along; approving the call is left to the client. A
        review that failed, was skipped or wants a person approves nothing.
        """
        assessment = invocation.get("assisted_approval_assessment")
        # Only a finished review has a recommendation.
        verdict = getattr(getattr(assessment, "recommendation", None), "value", None)
        if self.permission_mode != "assisted" or verdict != "approve":
            return False
        # A plan changes nothing, and a hook that asks wants a person.
        asked_by = (request, invocation.get("prompt_request"))
        if self.execution == "plan" or "hook" in (getattr(ask, "kind", None) for ask in asked_by):
            return False
        return not self._leaves_sandbox(request) and not await self.repository_may_answer()

    async def _was_judged(self, request: PermissionRequest, args: Mapping[str, object]) -> bool:
        """Whether the policies saw the call as *request* has it; a person's hook can change it."""
        judged = self._judged_calls.get(getattr(request, "tool_call_id", None))
        if judged is None:
            return False
        cwd = os.path.abspath(self._executor._cwd or os.getcwd())
        return await asyncio.to_thread(same_request, *judged, args, cwd)

    async def on_user_input_request(
        self,
        request: Mapping[str, Any],  # type: ignore[explicit-any]
        _invocation: dict[str, str],
    ) -> dict[str, object]:
        """Answer Copilot's ``ask_user`` tool through the web question form.

        Installed as ``interaction.on_user_input_request`` of ``create_session``; the SDK awaits
        it in its own loop. A question with choices becomes one single-select
        question; one without becomes a card with only a text field.

        :param request: SDK ``UserInputRequest``, e.g. ``{"question": "Which fix?",
            "choices": ["A", "B"], "allowFreeform": True}``.
        :returns: SDK ``UserInputResponse``: the chosen label or typed text, or the
            reason the question went unanswered.
        """
        question = str(request.get("question") or "")
        choices = [str(choice) for choice in request.get("choices") or []]
        handler = self._executor._ask_question_handler
        if handler is None or not question:
            return _no_user_input(_ASK_USER_UNAVAILABLE)
        if not choices:
            return await self._ask_free_text(question)
        outcome = await handler(
            {
                "questions": [
                    {
                        "question": question,
                        "options": [{"label": choice} for choice in choices],
                        "multiSelect": False,
                    }
                ]
            }
        )
        answers = outcome.get("answers") if isinstance(outcome, dict) else None
        answer = answers.get(question) if isinstance(answers, dict) else None
        if isinstance(answer, str) and answer:
            return _user_input_answer(answer, freeform=answer not in choices)
        return _no_user_input(outcome if isinstance(outcome, str) else _ASK_USER_UNAVAILABLE)

    async def on_elicitation_request(
        self,
        context: Mapping[str, Any],  # type: ignore[explicit-any]
    ) -> dict[str, object]:
        """Answer an MCP server's form elicitation through the web form.

        Installed as ``interaction.on_elicitation_request``. The SDK only sends it when a
        handler is set, so a server's ``ask_user`` tool stops failing with "declined".
        A ``url`` elicitation (OAuth and similar) cannot be shown here, so it is declined.

        :param context: SDK ``ElicitationContext``, e.g. ``{"message": "Which colour?",
            "requestedSchema": {...}, "mode": "form", "elicitationSource": "gateway"}``.
        :returns: SDK ``ElicitationResult``: ``{"action": "accept", "content": {...}}`` on
            submit, otherwise the action the user took.
        """
        from omnigent.server.schemas import ElicitationRequestParams

        if self._executor._form_elicitation_handler is None:
            return {"action": "cancel"}
        if context.get("mode", "form") != "form":
            return {"action": "decline"}
        # ``elicitationSource`` names the MCP server asking, so the form can say who asks.
        source = context.get("elicitationSource")
        params = ElicitationRequestParams(
            mode="form",
            message=str(context.get("message") or ""),
            requestedSchema=context.get("requestedSchema"),
            **({"elicitationSource": source} if isinstance(source, str) and source else {}),
        )
        result = await self._show_form(params)
        return {"action": "cancel"} if result is None else result.model_dump(exclude_none=True)

    async def _ask_free_text(self, question: str) -> dict[str, object]:
        from omnigent.inner.unwatched_answer import unwatched_answer
        from omnigent.server.schemas import ElicitationRequestParams

        result = await self._show_form(
            ElicitationRequestParams(
                mode="form",
                message="GitHub Copilot is asking a question",
                # Not ``tool_call``: "approve always" must never answer a question.
                phase="pre_tool_use",
                policy_name="copilot_sdk_ask_question",
                ask_user_question={
                    "questions": [{"question": question, "options": [], "multiSelect": False}]
                },
            )
        )
        if result is not None and result.action == "decline":
            return _no_user_input(_ASK_USER_DISMISSED)
        if result is not None and (reason := unwatched_answer(result)):
            return _no_user_input(reason)
        answer = (result.content or {}).get(question) if result and result.content else None
        if result is not None and result.action == "accept" and isinstance(answer, str) and answer:
            return _user_input_answer(answer, freeform=True)
        return _no_user_input(_ASK_USER_UNAVAILABLE)

    async def _show_form(
        self, params: ElicitationRequestParams, *, kind: str = ""
    ) -> ElicitationResult | None:
        """Show *params* as a web form; ``None`` when no form can be shown or it failed.

        :param kind: ``"permission_"`` for a card whose refusal is an answer to Copilot. The
            runner ends the turn when a person declines any other form.
        """
        handler = self._executor._form_elicitation_handler
        turn = self._turn
        if handler is None or turn is None:
            return None
        try:
            result = await handler(f"elicit_copilot_{kind}{uuid.uuid4().hex}", params)
            return result if turn is self._turn else None
        except Exception:  # a failed form must not abort the SDK session
            logger.exception("Copilot elicitation failed; cancelling the request")
            return None


def _tool_names(tools: list[ToolSpec]) -> frozenset[str]:
    return frozenset(spec["name"] for spec in tools if isinstance(spec.get("name"), str))


def _user_input_answer(answer: str, *, freeform: bool) -> dict[str, object]:
    """Build the SDK ``UserInputResponse`` for *answer*."""
    return {"answer": answer, "wasFreeform": freeform}


def _no_user_input(reason: str) -> dict[str, object]:
    """Tell Copilot why nobody answered.

    Copilot stores every reply as "User responded: ...", so ``web/src/lib/copilotQuestion.ts``
    knows a missing answer by this opening.
    """
    return _user_input_answer(f"No answer: {reason}", freeform=True)


def _with_byok_provider(
    session_options: Mapping[str, Any],  # type: ignore[explicit-any]
    provider: Mapping[str, object],
    model: str | None,
) -> dict[str, Any]:  # type: ignore[explicit-any]
    """Return *session_options* routed through a BYOK *provider*, with GitHub's Copilot API off."""
    options: dict[str, Any] = {  # type: ignore[explicit-any]
        **session_options,
        "github": {"capi": {"enabled": False}},
        "inference": {**session_options.get("inference", {}), **_byok_inference(provider, model)},
    }
    if model is not None:
        # The SDK selects a BYOK model by its provider-qualified id, ``provider/id``.
        options["model"] = f"{_BYOK_PROVIDER_NAME}/{model}"
    return options


def _qualify_sub_agent_models(
    options: dict[str, Any],  # type: ignore[explicit-any]
    resolve: Callable[[str], str | None],
) -> None:
    """Have a ``task`` call that names a model bare reach it over the model's own API.

    The runtime sends a bare name to the session's provider, whichever API the model speaks.
    *resolve* gives the connection's id for another spelling of a model, and for ``auto``.
    """
    from omnigent.gateway_models import is_copilot_auto

    inference = options["inference"]
    one_api = len(inference["providers"]) == 1
    qualified = (
        {}
        if one_api
        else {entry["id"]: f"{entry['provider']}/{entry['id']}" for entry in inference["models"]}
    )
    handlers = options["hooks"]["handlers"]
    decide = handlers["on_pre_tool_use"]

    async def on_pre_tool_use(hook_input: Any, invocation: Any) -> Any:  # type: ignore[explicit-any]
        output = await decide(hook_input, invocation)
        arguments = hook_input.get("toolArgs")
        if hook_input.get("toolName") != "task" or not isinstance(arguments, dict):
            return output
        name = arguments.get("model")
        if not isinstance(name, str) or not name.strip() or name in qualified.values():
            return output
        model = resolve(name)
        target = qualified.get(model) or (model if is_copilot_auto(name) else None)
        if target is None:
            return output
        return {**(output or {}), "modifiedArgs": {**arguments, "model": target}}

    options["hooks"] = {"handlers": {**handlers, "on_pre_tool_use": on_pre_tool_use}}


def _byok_inference(provider: Mapping[str, object], model: str | None) -> dict[str, object]:
    """Return SDK 2 ``inference`` options that send *model* through one BYOK *provider*.

    SDK 2 takes the connection as a named provider and keeps token limits and
    vision capabilities on the model entry instead of the connection.
    """
    named = {
        key: value
        for key, value in provider.items()
        if key not in ("max_prompt_tokens", "vision", "other_models")
    }
    named["name"] = _BYOK_PROVIDER_NAME
    providers = [named]
    models: list[dict[str, object]] = []
    if model is not None:
        models.append(_byok_model(model, _BYOK_PROVIDER_NAME, provider))
    # The connection's other models, for sub-agents: a provider speaks one API.
    for other in cast("list[dict[str, Any]]", provider.get("other_models", [])):
        name = _BYOK_PROVIDER_NAME
        if other["wire_api"] != named["wire_api"]:
            name = f"{_BYOK_PROVIDER_NAME}-{other['wire_api']}"
            if not any(entry["name"] == name for entry in providers):
                providers.append({**named, "name": name, "wire_api": other["wire_api"]})
        models.append(_byok_model(other["id"], name, other))
    return {"providers": providers, "models": models, "default_provider": _BYOK_PROVIDER_NAME}


def _byok_model(model: str, provider: str, limits: Mapping[str, Any]) -> dict[str, object]:  # type: ignore[explicit-any]
    """Return the SDK 2 model entry that serves *model* through *provider*."""
    entry: dict[str, object] = {"id": model, "provider": provider, "wire_model": model}
    if "max_prompt_tokens" in limits:
        entry["max_prompt_tokens"] = limits["max_prompt_tokens"]
    if limits.get("vision") is True:  # text-only models keep the SDK's default capabilities
        from copilot import ModelCapabilitiesOverride

        entry["capabilities"] = ModelCapabilitiesOverride.from_dict({"supports": {"vision": True}})
    return entry


def _skill_options(cwd: str, wanted: str | list[str]) -> dict[str, list[str]]:
    """The SDK's options for the skills that the CLI finds in *cwd* and the SDK does not."""
    from omnigent.spec.parser import _discover_skills, skill_matches_names

    folders = skill_folders(Path(cwd)) if wanted not in ("none", []) else []
    if not folders:
        return {}
    options = {"directories": [str(folder) for folder in folders]}
    disabled = switched_off_skills()
    if isinstance(wanted, list):
        found = (skill for folder in folders for skill in _discover_skills(folder, skipped=[]))
        disabled |= {
            # Copilot takes the name in the file, not the one of its folder.
            skill.display_name or skill.name
            for skill in found
            if not skill_matches_names(skill, wanted)
        }
    if disabled:
        options["disabled_skills"] = sorted(disabled)
    return options


def stop_as_note(message: Message) -> Message:
    """Return the stop marker as a plain note, and any other message as it is.

    A content filter in front of some models refuses the whole prompt when it holds the
    marker's own text.
    """
    if isinstance(message, dict) and is_interruption_marker(message):
        return {**message, "role": "note", "content": _STOPPED_REQUEST_NOTE}
    return message


def _only_notices(message: Message) -> bool:
    content = message.get("content")
    return bool(framework_notices(content)) and all(
        part.get("type") == FRAMEWORK_NOTICE_BLOCK_TYPE
        for part in content or ()
        if isinstance(part, dict)
    )


def with_file_text(messages: list[Message]) -> list[Message]:
    """Return the messages as the prompt replays them; the stored history stays as it is.

    Attached files and tool calls go into the message text, as the ACP path does; images
    stay as they are.
    """
    from omnigent._fork.tool_history import with_tool_details
    from omnigent.inner.acp_executor import AcpExecutor

    folded: list[Message] = []
    for message in map(stop_as_note, with_tool_details(messages)):
        parts = message.get("content")
        if isinstance(parts, list) and any(
            isinstance(part, dict) and part.get("type") == "input_file" for part in parts
        ):
            text = {"type": "input_text", "text": AcpExecutor._text_from_blocks(parts)}
            images = [p for p in parts if isinstance(p, dict) and p.get("type") == "input_image"]
            message = {**message, "content": [text, *images]}
        elif isinstance(parts, list) and all(
            isinstance(part, dict) and isinstance(part.get("text"), str) for part in parts
        ):
            message = {**message, "content": "\n".join(part["text"] for part in parts)}
        folded.append(message)
    return folded


def _follow_organization_rules(client: Any, options: dict[str, Any]) -> None:  # type: ignore[explicit-any]
    """Let Copilot keep to the files that the organization on GitHub excludes from it.

    Its terminal and ACP switch this on by a rollout flag that an SDK session does not fetch.
    A resume sends the same *options*. Copilot gets the list itself; without a GitHub sign-in
    there is none, and nothing waits for it.
    """
    known = inspect.signature(client.create_session).parameters
    if "experiments" in known or any(p.kind is p.VAR_KEYWORD for p in known.values()):
        experiments = options.get("experiments") or {}
        flags = {**(experiments.get("flags") or {}), "CONTENT_EXCLUSION": True}
        options["experiments"] = {**experiments, "flags": flags}


def _picture(part: object) -> tuple[str, str] | None:
    """The base64 data and the type of the picture in a content block, if it is one."""
    from omnigent.llms.adapters._content import parse_data_uri

    if not isinstance(part, dict) or part.get("type") != "input_image":
        return None
    url = part.get("image_url")
    image = parse_data_uri(url) if isinstance(url, str) else None
    if image and image.data and image.media_type.startswith("image/"):
        return image.data, image.media_type
    return None


def _digest(data: str) -> str:
    return hashlib.sha256(data.encode()).hexdigest()


def _named(names: list[str]) -> str:
    """The pictures with *names*, some of which can be empty, as part of a sentence."""
    known = ", ".join(f'"{name}"' for name in names if name)
    subject = "the picture" if len(names) == 1 else f"the {len(names)} pictures"
    return f"{subject} {known}".strip()


def image_attachments(messages: list[Message], *, cold: bool) -> list[Attachment]:
    """Attach user images from the same turns the prompt is replaying."""
    user_messages = [message for message in messages if message.get("role") == "user"]
    if not cold:
        user_messages = user_messages[-1:]
    attachments: list[Attachment] = []
    for message in user_messages:
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if image := _picture(part):
                attachments.append({"type": "blob", "data": image[0], "mimeType": image[1]})
    return attachments
