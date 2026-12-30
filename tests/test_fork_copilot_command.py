"""``omni copilot`` starts GitHub Copilot in the terminal, like ``omni claude`` Claude Code."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import click
import pytest
from click.testing import CliRunner, Result

from omnigent import cli as cli_module
from omnigent._fork import copilot_command
from omnigent.harnesses.copilot_native import bridge, main

_SERVER = "https://example.com"


@pytest.fixture
def launches(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every launch the command asks for; nothing starts."""
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(main, "run_copilot_native", lambda **options: seen.append(options))
    monkeypatch.setattr(cli_module, "_load_effective_config", dict)
    monkeypatch.setattr(cli_module, "_ensure_backend", lambda server: server or _SERVER)
    monkeypatch.setattr(
        cli_module, "_resolve_launch_project_id", lambda *, server, project_name: "proj_1"
    )
    monkeypatch.setattr("omnigent.chat._remote_headers", lambda **_options: {})
    monkeypatch.setattr(copilot_command, "_in_a_terminal", lambda: True)
    return seen


def _copilot(*args: str) -> Result:
    return CliRunner().invoke(cli_module.cli, ["copilot", *args])


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ((), {"session_id": None, "resume_picker": False, "extra_args": ()}),
        (("--resume",), {"session_id": None, "resume_picker": True}),
        (("--resume", "conv_abc123"), {"session_id": "conv_abc123", "resume_picker": False}),
        (("--continue",), {"session_id": "conv_latest", "resume_picker": False}),
        (("-p", "fix it"), {"prompt": "fix it", "extra_args": ()}),
        (("--project", "factory"), {"project_id": "proj_1"}),
        (("--host", "--model", "m1"), {"extra_args": ("--model", "m1")}),
        (("--server", "https://a.example.com"), {"server": "https://a.example.com"}),
        # Copilot's own arguments pass, also one that ``omni run`` has under the same name.
        (("--allow-tool", "x"), {"extra_args": ("--allow-tool", "x")}),
        (("--", "--agent", "mine"), {"extra_args": ("--agent", "mine")}),
    ],
)
def test_the_command_starts_the_terminal(
    launches: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    args: tuple[str, ...],
    expected: dict[str, Any],
) -> None:
    monkeypatch.setattr(
        "omnigent.chat._resolve_latest_conversation_id",
        lambda **options: "conv_latest" if options["agent_name"] == main._AGENT_NAME else None,
    )

    result = _copilot(*args)

    assert result.exit_code == 0, result.output
    [launch] = launches
    assert expected.items() <= launch.items()


def test_run_with_the_terminal_harness_hands_the_first_message_on() -> None:
    """``omni run --harness copilot-native -p "..."`` does the same as ``omni copilot -p``."""
    assert cli_module._NATIVE_TERMINAL_DISPATCH_SPECS["copilot"].prompt_param == "prompt"


def test_a_first_message_from_a_script_names_the_command_that_answers(
    launches: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a terminal it would end with 0 and no answer."""
    monkeypatch.setattr(copilot_command, "_in_a_terminal", lambda: False)
    monkeypatch.setattr(cli_module, "_ensure_backend", lambda _server: pytest.fail("started"))

    result = _copilot("-p", "fix it")

    assert result.exit_code == 2, result.output
    assert "run --harness copilot -p" in " ".join(result.output.split())
    assert launches == []
    # `omni run --harness copilot-native -p` reaches the launcher without the command.
    launch = copilot_command._run_with_start(lambda **_options: pytest.fail("started"), main)
    with pytest.raises(click.UsageError, match="run --harness copilot -p"):
        launch(prompt="fix it")


def test_continue_without_an_earlier_terminal_says_so(
    launches: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("omnigent.chat._resolve_latest_conversation_id", lambda **_options: None)

    result = _copilot("-c")

    assert result.exit_code != 0
    assert "no earlier GitHub Copilot terminal" in result.output
    assert launches == []


def _chat_options() -> list[str]:
    """Every option of ``omni run`` that the terminal does not take, in each spelling."""
    return [
        spelling
        for option in cli_module.run.params
        if isinstance(option, click.Option)
        and not copilot_command._SHARED & set(option.opts)
        and "--help" not in option.opts
        for spelling in (*option.opts, *option.secondary_opts)
        if spelling.startswith("--")
    ]


@pytest.mark.parametrize("option", [*_chat_options(), "agent.yaml"])
def test_what_only_the_chat_takes_names_its_command(
    launches: list[dict[str, Any]], option: str
) -> None:
    """An option of the old command never goes to Copilot or nowhere in silence."""
    flags = {
        spelling
        for param in cli_module.run.params
        if isinstance(param, click.Option) and param.is_flag
        for spelling in (*param.opts, *param.secondary_opts)
    }
    takes_value = option.startswith("--") and option not in flags

    result = _copilot(option, *(("value",) if takes_value else ()))

    assert result.exit_code == 2, result.output
    message = " ".join(result.output.split())
    assert option in message
    assert "run --harness copilot`" in message
    assert launches == []


def test_the_command_is_listed_with_its_help_without_the_sdk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("omnigent.onboarding.copilot_auth.copilot_sdk_installed", lambda: False)

    assert "\n  copilot " in CliRunner().invoke(cli_module.cli, ["--help"]).output
    help_text = _copilot("--help").output
    assert "Launch GitHub Copilot with Omnigent." in help_text
    assert "--system-prompt" not in help_text


async def test_a_new_terminal_gets_its_project_and_first_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Upstream's launcher knows neither; both reach the server once."""
    sent: list[dict[str, Any]] = []

    async def post_initial_prompt(**options: Any) -> None:
        sent.append(options)

    class Client:
        async def post(self, url: str, *, data: dict[str, str], **_options: Any) -> Any:
            sent.append(json.loads(data["metadata"]))
            raise RuntimeError("stop here")

    monkeypatch.setattr("omnigent.native.native_terminal.post_initial_prompt", post_initial_prompt)

    async def prepared(**_options: Any) -> Any:
        return main.PreparedCopilotTerminal(
            session_id="conv_1",
            terminal_id="t",
            tmux_socket=None,
            tmux_target=None,
            reattached=False,
        )

    prepare = copilot_command._prepare_and_send(prepared, main)
    token = copilot_command._start.set(copilot_command._Start("hello", "proj_1"))
    try:
        await prepare(base_url=_SERVER, headers={})
        with pytest.raises(RuntimeError, match="stop here"):
            await main._create_copilot_session(Client(), b"", terminal_launch_args=None)
    finally:
        copilot_command._start.reset(token)

    first_message, metadata = sent
    assert (first_message["session_id"], first_message["prompt"]) == ("conv_1", "hello")
    assert "proj_1" in json.dumps(metadata)


async def test_a_chat_without_a_terminal_names_the_command_that_resumes_it() -> None:
    async def refuse(**_options: Any) -> Any:
        raise click.ClickException("Conversation 'conv_1' is not a copilot-native session.")

    with pytest.raises(click.ClickException) as refused:
        await copilot_command._prepare_and_send(refuse, main)(session_id="conv_1")

    assert "run --harness copilot --resume conv_1`" in refused.value.message


@pytest.mark.parametrize("recorded", [True, False])
def test_the_hint_of_a_relaunched_terminal_is_true(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, recorded: bool
) -> None:
    hints: list[dict[str, Any]] = []
    monkeypatch.setattr(bridge, "copilot_session_recording_exists", lambda _session: recorded)
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    hint = copilot_command._true_resume_hint(lambda **options: hints.append(options), main)
    token = copilot_command._start.set(copilot_command._Start(session_id="conv_1"))
    try:
        hint(agent_label="copilot")
    finally:
        copilot_command._start.reset(token)

    assert hints == [{"agent_label": "copilot", "restored": recorded}]
