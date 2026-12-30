"""``omni copilot`` starts GitHub Copilot in the terminal, as ``omni claude`` starts Claude Code.

Upstream's command is short for ``omni run --harness copilot``, the chat without a terminal. That
stays reachable under its long name, and an option that only the chat has is refused with it.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import dataclasses
import functools
import json
import sys
from collections.abc import Callable
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    import click

_CLI = "omnigent.cli"
_MAIN = "omnigent.harnesses.copilot_native.main"
_CHAT = "run --harness copilot"
_OWN_ARGUMENTS = "Arguments after `--` go to GitHub Copilot itself."
# What the terminal takes of the options of ``run``; it refuses the others.
_SHARED = frozenset({"--server", "--resume", "--continue", "--model", "--prompt", "--host"})


@dataclasses.dataclass
class _Start:
    """What a launch has besides the parameters that upstream's launcher knows."""

    prompt: str | None = None
    project_id: str | None = None
    session_id: str | None = None


_start: ContextVar[_Start] = ContextVar("copilot_terminal_start")


def _chat_only(module: Any, given: str) -> Exception:
    prog = module.cli_invocation()
    return module.click.UsageError(
        f"`{prog} copilot` starts GitHub Copilot in your terminal, which does not take {given}. "
        f"Use `{prog} {_CHAT}` with it to chat without that terminal. {_OWN_ARGUMENTS}"
    )


def _in_a_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _require_terminal(prompt: str | None) -> None:
    """Refuse a first message from a script, which would end with neither answer nor error."""
    import click

    from omnigent.cli_invocation import cli_invocation

    if prompt and not _in_a_terminal():
        raise click.UsageError(
            "GitHub Copilot's terminal needs an interactive terminal, and its answer to "
            f'-p/--prompt would not be printed here. Use `{cli_invocation()} {_CHAT} -p "..."` '
            "in a script."
        )


def _refused_options(module: Any) -> list[click.Parameter]:
    """The options of ``run`` that the terminal does not have, each of which says so."""
    import click

    def refuse(ctx: click.Context, param: click.Parameter, value: object) -> None:
        if ctx.get_parameter_source(param.name or "") is click.core.ParameterSource.COMMANDLINE:
            raise _chat_only(module, "/".join((*param.opts, *param.secondary_opts)))

    return [
        click.Option(
            [*option.opts, option.name]
            if not option.secondary_opts
            else [f"{option.opts[-1]}/{option.secondary_opts[-1]}", option.name],
            is_flag=option.is_flag,
            default=False if option.is_flag else None,
            hidden=True,
            expose_value=False,
            callback=refuse,
        )
        for option in module.run.params
        if isinstance(option, click.Option) and option.name and not _SHARED & set(option.opts)
    ]


def _latest_session(module: Any, server: str) -> str:
    from omnigent.chat import _remote_headers, _resolve_latest_conversation_id
    from omnigent.native.native_coding_agents import COPILOT_NATIVE_AGENT_NAME

    latest = _resolve_latest_conversation_id(
        base_url=server,
        agent_name=COPILOT_NATIVE_AGENT_NAME,
        headers=_remote_headers(server_url=server, host_id=None),
    )
    if latest is None:
        raise module.click.ClickException(
            "There is no earlier GitHub Copilot terminal to continue."
        )
    return str(latest)


def _terminal_command(original: click.Command, module: Any) -> click.Command:
    import click

    from omnigent._startup_events import observe_native_startup

    @observe_native_startup("copilot-native")  # type: ignore[arg-type]
    def copilot(
        server: str | None,
        resume: str | None,
        resume_latest: bool,
        model: str | None,
        prompt: str | None,
        project: str | None,
        copilot_args: tuple[str, ...],
    ) -> None:
        if copilot_args and not copilot_args[0].startswith("-"):
            raise _chat_only(module, f"an agent ({copilot_args[0]})")
        _require_terminal(prompt)
        choice = module._split_resume_value(resume)
        chosen = choice.picker or choice.conversation_id is not None
        module._reject_project_on_resume(project, resuming=chosen or resume_latest)

        config = module._load_effective_config()
        server = module._ensure_backend(config.get("server") if server is None else server)
        session_id = choice.conversation_id
        if resume_latest and not chosen:
            session_id = _latest_session(module, server)

        from omnigent.harnesses.copilot_native import main

        # With the parameters that `_run_with_start` adds.
        launch: Callable[..., None] = main.run_copilot_native
        launch(
            server=server,
            session_id=session_id,
            resume_picker=choice.picker,
            # The runner adds the arguments of the host's configuration.
            extra_args=(*(("--model", model) if model else ()), *copilot_args),
            auto_open_conversation=module._resolve_auto_open_conversation_from_config(config),
            prompt=prompt,
            project_id=(
                module._resolve_launch_project_id(server=server, project_name=project)
                if project is not None
                else None
            ),
        )

    options = [
        click.Option(
            ["--server"],
            help=(
                "Remote omnigent URL. Ensures the host daemon, asks the daemon-spawned runner to "
                'launch GitHub Copilot, and attaches this TTY. Pass --server "" to auto-spawn a '
                "persistent local server in the background and use that instead of a remote one."
            ),
        ),
        click.Option(
            ["-r", "--resume"],
            is_flag=False,
            flag_value=module._RESUME_PICKER_SENTINEL,
            help=(
                "Resume a prior Omnigent conversation. With a conversation id (e.g. "
                "``--resume conv_abc123``) attaches directly; with no value opens an "
                "interactive picker scoped to GitHub Copilot's terminal sessions."
            ),
        ),
        click.Option(
            ["-c", "--continue", "resume_latest"],
            is_flag=True,
            help="Continue the most recent GitHub Copilot terminal session.",
        ),
        click.Option(["--model"], help="GitHub Copilot model to start with."),
        click.Option(
            ["-p", "--prompt"], help="Send this as the first message after GitHub Copilot starts."
        ),
        click.Option(
            ["--project"],
            metavar="NAME",
            callback=module._launch_project_name,
            help=(
                "File the new session in your project named NAME, creating the project if you "
                "have none by that name."
            ),
        ),
        # A no-op, as for Claude Code: the host daemon always runs.
        click.Option(["--host"], is_flag=True, hidden=True, expose_value=False),
    ]
    command = click.Command(
        "copilot",
        callback=copilot,
        params=[
            *options,
            *_refused_options(module),
            click.Argument(["copilot_args"], nargs=-1, type=click.UNPROCESSED),
        ],
        context_settings={"ignore_unknown_options": True, "allow_extra_args": True},
        help=(
            "Launch GitHub Copilot with Omnigent.\n\n"
            "\b\n"
            "Examples:\n"
            "  omnigent copilot\n"
            "  omnigent copilot --resume conv_abc123\n"
            "  omnigent copilot --resume                 # interactive picker\n"
            '  omnigent copilot --project "factory workers"\n'
            f"  omnigent {_CHAT}       # chat without GitHub Copilot's own terminal\n\n"
            f"{_OWN_ARGUMENTS}"
        ),
    )
    module.cli.add_command(command)
    return command


def _run_with_start(original: Callable[..., None], module: Any) -> Any:
    @functools.wraps(original)
    def run_copilot_native(
        *, prompt: str | None = None, project_id: str | None = None, **options: Any
    ) -> None:
        _require_terminal(prompt)  # `omni run --harness copilot-native -p` comes straight here.
        token = _start.set(_Start(prompt, project_id))
        try:
            original(**options)
        finally:
            _start.reset(token)

    return run_copilot_native


class _FilesInProject:
    """A server client that files the session it creates in a project."""

    def __init__(self, client: Any, project_id: str) -> None:
        self._client = client
        self._project_id = project_id

    async def post(self, url: str, *, data: dict[str, str], **options: Any) -> Any:
        from omnigent.native.native_terminal import file_in_launch_project

        metadata = json.loads(data["metadata"])
        file_in_launch_project(metadata, self._project_id)
        return await self._client.post(url, data={"metadata": json.dumps(metadata)}, **options)


def _create_in_project(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    async def create(client: Any, bundle: bytes, **options: Any) -> str:
        start = _start.get(None)
        if start is not None and start.project_id is not None:
            client = _FilesInProject(client, start.project_id)
        return str(await original(client, bundle, **options))

    return create


def _prepare_and_send(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    async def prepare(**options: Any) -> Any:
        from omnigent._startup_events import record_startup_event
        from omnigent.cli_common import cli_invocation
        from omnigent.native.native_terminal import post_initial_prompt

        try:
            prepared = await original(**options)
        except module.click.ClickException as exc:
            if exc.message.endswith("is not a copilot-native session."):
                exc.message += (
                    f" To resume a chat without a terminal, run `{cli_invocation()} {_CHAT} "
                    f"--resume {options['session_id']}`."
                )
            raise
        record_startup_event("terminal_available", session_id=prepared.session_id)
        start = _start.get(None)
        if start is None:
            return prepared
        start.session_id = prepared.session_id
        if start.prompt:
            await post_initial_prompt(
                base_url=options["base_url"],
                headers=options["headers"],
                session_id=prepared.session_id,
                prompt=start.prompt,
                auth=None,
                harness_name="GitHub Copilot",
            )
            record_startup_event("initial_prompt_submitted")
        return prepared

    return prepare


def _attach_timed(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    async def attach(prepared: Any) -> None:
        from omnigent._startup_events import record_startup_event

        record_startup_event("terminal_attach_started")
        await original(prepared)
        record_startup_event("terminal_attach_exited")

    return attach


def _true_resume_hint(original: Callable[..., None], module: Any) -> Any:
    """Copilot's recording on this computer is what the new terminal continues."""

    @functools.wraps(original)
    def hint(**options: Any) -> None:
        from omnigent._fork.copilot_import import recorded_id
        from omnigent.harnesses.copilot_native import bridge

        start = _start.get(None)
        session_id = start.session_id if start else None
        restored = session_id is not None and bridge.copilot_session_recording_exists(
            recorded_id(session_id)
        )
        original(**{**options, "restored": restored})

    return hint


def _takes_a_prompt(original: dict[str, Any], module: Any) -> dict[str, Any]:
    return {**original, "copilot": dataclasses.replace(original["copilot"], prompt_param="prompt")}


for _patch in (
    Patch(
        _CLI,
        "copilot",
        _terminal_command,
        None,
        "`omni copilot` starts the terminal, as the commands of Claude Code and Codex do",
    ),
    Patch(
        _CLI,
        "_harness_extra_checks",
        lambda original, _module: lambda: {**original(), "copilot": lambda: True},
        "809ef6a40611b0f2",
        "list `omni copilot` without the Copilot SDK, which its terminal does not use",
    ),
    Patch(
        _CLI,
        "_NATIVE_TERMINAL_DISPATCH_SPECS",
        _takes_a_prompt,
        None,
        "`omni run --harness copilot-native` takes a first message too",
    ),
    Patch(
        _MAIN,
        "run_copilot_native",
        _run_with_start,
        "13cd96663a39f684",
        "start a Copilot terminal with a first message and in a project",
    ),
    Patch(
        _MAIN,
        "_create_copilot_session",
        _create_in_project,
        "6a34785278f0c01e",
        "file a new Copilot terminal in the project named on the command line",
    ),
    Patch(
        _MAIN,
        "_prepare_copilot_terminal_via_daemon",
        _prepare_and_send,
        "4797f9c6c80c10b9",
        "send the first message once, and name the command for a session without a terminal",
    ),
    Patch(
        _MAIN,
        "_attach_terminal_resource",
        _attach_timed,
        "91d105b06351a2b8",
        "time the start of a Copilot terminal as that of Claude Code and Codex",
    ),
    Patch(
        _MAIN,
        "echo_native_cold_resume_hint",
        _true_resume_hint,
        "a32e0803ab55a7e9",
        "say that a relaunched Copilot terminal goes on with its conversation",
    ),
):
    register(_patch)
