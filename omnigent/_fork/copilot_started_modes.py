"""The permission mode of a Copilot session that nobody opened in New Chat.

A schedule, an agent, an agent file and Factory choose one mode by name, as for Claude Code and
Codex. Those two keep it as launch arguments. A Copilot session keeps it as the labels that also
hold a person's choice, so each form of Copilot applies it and reads it back in one way.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from omnigent._fork.copilot_modes import EXECUTION, LABEL, MODE
from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.entities import Conversation

# Each form of Copilot, by how it runs.
_FORMS = {"terminal": "copilot-native", "headless": "copilot", "acp": "acp:copilot-cli"}
_TERMINAL = _FORMS["terminal"]
# The one name of a mode, and the permission and execution mode it stands for.
MODES = {
    "manual": ("manual", "agent"),
    "assisted": ("assisted", "agent"),
    "plan": ("manual", "plan"),
    "allow-all": ("allow-all", "agent"),
}
# How much a mode runs without a person; any other value of an agent file asks, like manual.
FREEDOM = {"assisted": 1, "allow-all": 2, "bypassPermissions": 2}
# Values of an agent file that choose no mode: unset, YAML ``null`` (parsed to text), the ACP
# default.
NO_SPEC_MODE = (None, "", "None", "auto")
_SETTINGS = "omnigent.server.scheduled.harness_settings"
_FIRE = "omnigent.server.scheduled.fire"
_ORCHESTRATION = "omnigent.server.routes._sessions.orchestration"


def copilot_form(harness: str | None, declared: str | None = None) -> str | None:
    """The form of Copilot behind *harness*, or ``None`` for another program.

    :param declared: The id before it became canonical, which for ACP names the agent.
    """
    from omnigent.harness_entries import harness_entry

    entry = harness_entry(declared if harness == "acp" else harness)
    return _FORMS[entry.kind] if entry is not None and entry.program == "copilot" else None


def mode_labels(form: str, mode: str) -> dict[str, str]:
    """The labels that start *form* in *mode*, a key of :data:`MODES`."""
    permission, execution = MODES[mode]
    return {LABEL: form, MODE: permission, EXECUTION: execution}


def session_mode(labels: Mapping[str, str]) -> str | None:
    """The one name of the mode a Copilot session is in, or ``None`` without a stored mode."""
    if copilot_form(labels.get(LABEL)) is None or labels.get(MODE) not in MODES:
        return None
    # Allow all stays visible as such: whoever asks also checks whether approval is skipped.
    planned = labels.get(EXECUTION) == "plan" and labels[MODE] != "allow-all"
    return "plan" if planned else labels[MODE]


def _table() -> dict[str, list[str]]:
    from omnigent.native.permission_modes import PERMISSION_LAUNCH_ARGS

    return PERMISSION_LAUNCH_ARGS[_TERMINAL]


def split_mode_args(args: Sequence[str] | None) -> tuple[list[str], str | None]:
    """Take a mode of the table out of the terminal's *args*: what is left, and the mode."""
    left = list(args or ())
    for mode, needle in sorted(_table().items(), key=lambda item: -len(item[1])):
        for start in range(len(left) - len(needle) + 1):
            if left[start : start + len(needle)] == needle:
                return left[:start] + left[start + len(needle) :], mode
    return left, None


def _capped(mode: str, own: object) -> str:
    """*mode*, or the agent file's *own* mode when that asks a person more often."""
    if own in NO_SPEC_MODE or FREEDOM.get(mode, 0) <= FREEDOM.get(str(own), 0):
        return mode
    return str(own) if own in ("plan", "assisted") else "manual"


def started_modes(
    harness: str | None,
    declared: str | None,
    args: list[str] | None,
    spec: Any,
    chosen: dict[str, str],
    *inherited: dict[str, str],
) -> tuple[list[str] | None, dict[str, str]]:
    """The launch arguments and mode labels to store for a new session.

    :param args: The arguments resolved for it; the mode in them becomes labels.
    :param spec: Its agent, whose own mode an inherited one does not loosen.
    :param chosen: The labels of a mode the request itself names, which win.
    :param inherited: Labels of the automation or session that starts it. Upstream does not know
        which ACP agent it starts, so they are removed here when it is not Copilot.
    """
    if spec is not None:
        declared = declared or spec.executor.config.get("harness")
    form = copilot_form(harness, declared)
    if form is None:
        for labels in inherited:
            if copilot_form(labels.get(LABEL)):
                for key in (LABEL, MODE, EXECUTION):
                    labels.pop(key, None)
        return args, chosen
    mode = None
    if form == _TERMINAL:
        left, mode = split_mode_args(args)
        args = left or None
    if MODE in chosen:
        return args, chosen
    mode = mode or next(filter(None, map(session_mode, inherited)), None)
    if mode is None:
        return args, chosen
    own = spec.executor.config.get("permission_mode") if spec is not None else None
    return args, mode_labels(form, _capped(mode, own))


def requested_labels(form: str | None, body: Any) -> dict[str, str]:
    """The labels of a mode that an agent, or Factory, names for the session it starts.

    Another combination gets none, and upstream refuses it as for every harness.
    """
    from omnigent.errors import ErrorCode, OmnigentError
    from omnigent.native.permission_modes import created_session_launch_args

    mode = body.permission_mode
    if (
        form is None
        or mode is None
        or body.sub_agent_name
        or body.terminal_launch_args is not None
        or body.execution_mode is not None
    ):
        return {}
    try:
        # Every form takes the modes of the terminal, and none that skips approval.
        created_session_launch_args(_TERMINAL, mode)
    except ValueError as exc:
        raise OmnigentError(str(exc), code=ErrorCode.INVALID_INPUT) from exc
    return mode_labels(form, mode)


def _spec_launch_args(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    """Read ``permission_mode`` of an agent file for the terminal, as for Claude Code.

    Allow all is left out: with Copilot only a person or a task chooses it.
    """

    @functools.wraps(original)
    def derive(spec: Any, **kwargs: Any) -> list[str] | None:
        if copilot_form(spec.executor.config.get("harness")) != _TERMINAL:
            return original(spec, **kwargs)
        mode = spec.executor.config.get("permission_mode")
        return list(_table()[mode]) if mode in ("manual", "assisted", "plan") else None

    return derive


def _labels_for_mode(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    @functools.wraps(original)
    def options(harness: str, permission_mode: str) -> Any:
        # Of ACP agents only Copilot has modes here; ``started_modes`` sorts out the others.
        form = copilot_form(harness, _FORMS["acp"])
        if form is None:
            return original(harness, permission_mode)
        return (None, mode_labels(form, permission_mode)) if permission_mode in MODES else None

    return options


def _session_mode(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    @functools.wraps(original)
    def mode(session: Conversation, harness: str) -> str | None:
        form = copilot_form(session.labels.get(LABEL))
        if form and form == copilot_form(harness, _FORMS["acp"]):
            return session_mode(session.labels)
        return original(session, harness)

    return mode


def _source_mode(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    @functools.wraps(original)
    def mode(source: Conversation) -> str | None:
        return session_mode(source.labels) or original(source)

    return mode


def _launch_mode(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    """Keep the review of an agent's schedules as it is for Copilot: every one is asked."""

    @functools.wraps(original)
    def mode(session: Conversation, harness: str) -> str | None:
        return None if harness == _TERMINAL else original(session, harness)

    return mode


def _skipping_mode(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    @functools.wraps(original)
    def mode(conv: Conversation, **kwargs: Any) -> str | None:
        if session_mode(conv.labels) == "allow-all":
            return "allow-all"
        return original(conv, **kwargs)

    return mode


def _task_harness(harness: str | None, executor: Any) -> str | None:
    """*harness* with the name of its ACP agent, which only the agent file has."""
    if harness != "acp" or executor is None:
        return harness
    return executor.config.get("harness") or harness


def _too_free(mode: str, executor: Any) -> str | None:
    """Why a task may not run its agent in *mode*, or ``None``."""
    own = executor.config.get("permission_mode") if executor is not None else None
    if _capped(mode, own) == mode:
        return None
    return (
        f"The agent's own permission mode is {own!r}, so an automation can't run it in {mode!r}. "
        "Choose a mode that asks as often, or change the agent."
    )


def _task_support(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    """Check a task's mode for every form of Copilot; upstream knows only terminals."""

    @functools.wraps(original)
    async def validate(
        *,
        permission_mode: str | None,
        agent: Any,
        agent_cache: Any,
        one_time_session: Conversation | None = None,
        source: Conversation | None = None,
        **kwargs: Any,
    ) -> str | None:
        from omnigent.errors import ErrorCode, OmnigentError

        if permission_mode in MODES:
            harness, executor = await module._scheduled_agent_executor(agent, agent_cache)
            override = one_time_session.harness_override if one_time_session else None
            form = copilot_form(override or _task_harness(harness, executor))
            if form and (problem := _too_free(permission_mode, executor)):
                raise OmnigentError(problem, code=ErrorCode.INVALID_INPUT)
            if form and form != _TERMINAL:
                if source is not None:
                    await module.role_source_launch_options(
                        source, agent, permission_mode, agent_cache, harness_override=harness
                    )
                return harness
        result: str | None = await original(
            permission_mode=permission_mode,
            agent=agent,
            agent_cache=agent_cache,
            one_time_session=one_time_session,
            source=source,
            **kwargs,
        )
        return result

    return validate


def _task_launch_options(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    """Give a run of a task the labels of its mode, checked again: its agent can change."""

    @functools.wraps(original)
    async def launch_options(
        deps: Any, task: Any, *, harness: str | None, executor: Any, **kwargs: Any
    ) -> tuple[list[str] | None, dict[str, str]]:
        harness = _task_harness(harness, executor)
        form = copilot_form(harness)
        if (
            form
            and task.permission_mode
            and (problem := _too_free(task.permission_mode, executor))
        ):
            raise module._CannotLaunchScheduledFire(
                problem, error_code=module.UNATTENDED_PERMISSION_ERROR_CODE
            )
        args, labels = await original(deps, task, harness=harness, executor=executor, **kwargs)
        if form == _TERMINAL:
            left, mode = split_mode_args(args)
            args = left or None
            if mode:
                labels = {**labels, **mode_labels(_TERMINAL, mode)}
        return args, labels

    return launch_options


def _uploaded_modes(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    """Store the mode of an uploaded agent file as labels too."""

    @functools.wraps(original)
    def persist(*args: Any, **kwargs: Any) -> Any:
        from omnigent.server.schemas import SessionCreateMetadata

        labelled = [_with_labels(a) if isinstance(a, SessionCreateMetadata) else a for a in args]
        return original(*labelled, **kwargs)

    return persist


def refuse_without_approvals(
    harness: str | None, args: Sequence[str] | None, labels: Mapping[str, str]
) -> None:
    """Refuse launch arguments or a label that start a session without permission checks."""
    from omnigent.errors import ErrorCode, OmnigentError
    from omnigent.server.scheduled.fire import launch_args_skip_approval
    from omnigent.server.scheduled.harness_settings import CODEX_NATIVE_BYPASS_SANDBOX_LABEL_KEY

    if (
        launch_args_skip_approval(list(args or ()), harness=harness)
        or labels.get(CODEX_NATIVE_BYPASS_SANDBOX_LABEL_KEY) == "1"
        or any(arg.startswith("--allow-all") or arg == "--yolo" for arg in args or ())
    ):
        raise OmnigentError(
            "A session cannot skip permission checks with launch arguments such as --yolo or "
            "--allow-all-tools. Remove them and choose a permission mode when you start the chat.",
            code=ErrorCode.INVALID_INPUT,
        )


# The agent file whose upload is being stored.
_uploaded_spec: ContextVar[Any] = ContextVar("copilot_uploaded_spec", default=None)


def _checked_upload(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    """Refuse arguments that skip approval, as the creation of a session from an agent does."""

    @functools.wraps(original)
    def create(*args: Any, **kwargs: Any) -> Any:
        from omnigent.server.bundles import validate_agent_bundle

        call = inspect.signature(original).bind(*args, **kwargs)
        metadata = call.arguments["metadata"]
        spec = call.arguments.get("spec")
        if spec is None:
            spec = call.arguments["spec"] = validate_agent_bundle(
                call.arguments["bundle_bytes"],
                enforce_handler_allowlist=True,
                validate_policy_params=True,
            )
        if copilot_form(module._spec_harness(spec), spec.executor.config.get("harness")):
            refuse_without_approvals(
                _TERMINAL, metadata.terminal_launch_args, metadata.labels or {}
            )
        token = _uploaded_spec.set(spec)
        try:
            return original(*call.args, **call.kwargs)
        finally:
            _uploaded_spec.reset(token)

    return create


def _with_labels(metadata: Any) -> Any:
    left, mode = split_mode_args(metadata.terminal_launch_args)
    if mode is None:
        return metadata
    spec = _uploaded_spec.get()
    own = spec.executor.config.get("permission_mode") if spec is not None else None
    labels = {**(metadata.labels or {}), **mode_labels(_TERMINAL, _capped(mode, own))}
    return metadata.model_copy(update={"terminal_launch_args": left or None, "labels": labels})


register(
    Patch(
        "omnigent.server.launch_resolver",
        "_derive_terminal_launch_args_from_spec",
        _spec_launch_args,
        "54221f3495dba15a",
        "an agent file sets the permission mode of a Copilot terminal",
    )
)
for _name, _factory, _print, _reason in (
    (
        "permission_mode_launch_options",
        _labels_for_mode,
        "e9edaa64068612cd",
        "a Copilot mode is stored as labels",
    ),
    (
        "session_permission_mode",
        _session_mode,
        "e12da2f3f00e4c5f",
        "the mode of a Copilot session is in its labels",
    ),
    (
        "source_permission_mode",
        _source_mode,
        "a27c39f48f8af0aa",
        "the mode of a Copilot session is in its labels",
    ),
    (
        "_launch_permission_mode",
        _launch_mode,
        "334cd34540770701",
        "a schedule that a Copilot agent makes is always asked for",
    ),
    (
        "validate_scheduled_permission_support",
        _task_support,
        "d6bb6db24bb1b398",
        "a task runs each form of Copilot in its mode",
    ),
):
    register(Patch(_SETTINGS, _name, _factory, _print, _reason))
register(
    Patch(
        _FIRE,
        "session_approval_skipping_mode",
        _skipping_mode,
        "0d46636feb421fc8",
        "a task that asks for approval does not wake a Copilot session that skips it",
    )
)
register(
    Patch(
        _FIRE,
        "_permission_mode_launch_options",
        _task_launch_options,
        "d7414c53f7f052b6",
        "a scheduled run starts Copilot in the task's mode",
        layer=1,
    )
)
register(
    Patch(
        _ORCHESTRATION,
        "_create_session_from_bundle",
        _checked_upload,
        "fb45081679518a8f",
        "an upload cannot start a Copilot terminal that skips approval",
    )
)
for _name, _print in (
    ("_persist_session_for_uploaded_agent", "44fbcbca24132a32"),
    ("_persist_stored_session_bundle", "ce2d67e05eae8af8"),
):
    register(
        Patch(
            _ORCHESTRATION,
            _name,
            _uploaded_modes,
            _print,
            "an uploaded agent file sets the permission mode of a Copilot terminal",
            layer=1,
        )
    )
