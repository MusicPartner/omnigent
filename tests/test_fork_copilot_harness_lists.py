"""Copilot has what upstream's fixed lists give to Claude Code and Codex only."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent import cli
from omnigent._fork import copilot_harness_lists
from omnigent.harness_plugins import harness_capabilities
from omnigent.harnesses.copilot_native import bridge
from omnigent.inner.copilot_executor import CopilotExecutor
from omnigent.inner.executor import Message
from omnigent.inner.native_attachments import framework_text_notice_block
from omnigent.repl import _resume_picker
from omnigent.runtime import host_restart
from omnigent.server import message_sender
from omnigent.server.routes.sessions import routes_core
from omnigent.util import reasoning_effort
from tests.inner.test_copilot_executor import _ev, _FakeSession, _install_fake_copilot, _user


@pytest.mark.parametrize(
    "names",
    [
        cli._OS_ENV_HARNESSES,
        cli._DEFAULT_HARNESS_PROMPTS,
        host_restart._NOTICE_HARNESSES,
        message_sender._NOTICE_HARNESSES,
    ],
    ids=["file-tools", "own-prompt", "restart-notice", "sender-notice"],
)
def test_a_list_names_copilot_beside_the_claude_sdk(names: Any) -> None:
    assert {"claude-sdk", "copilot"} <= set(names)


def test_the_rewind_list_holds_what_it_accepts_and_keeps_it_when_it_grows() -> None:
    names = routes_core._REWIND_HARNESSES
    assert sorted(names) == ["acp", "claude-native", "claude-sdk", "copilot"]
    for grown in (names, names | {"example"}):
        assert "acp:copilot-cli--own" in grown
        assert "codex" not in grown and None not in grown
    assert "example" in names | {"example"}


def test_the_sdk_form_takes_file_mentions_and_every_effort() -> None:
    assert harness_capabilities()["copilot"].workspace_file_mentions is True
    assert reasoning_effort.COPILOT_EFFORTS == reasoning_effort.COPILOT_NATIVE_EFFORTS
    assert "max" in reasoning_effort.COPILOT_EFFORTS


@pytest.mark.parametrize(
    ("before", "signed_in", "expected"),
    [
        (None, True, "copilot"),
        ("kimi", True, "copilot"),
        ("claude-sdk", True, "claude-sdk"),
        ("codex", True, "codex"),
        ("pi", True, "pi"),
        ("kimi", False, "kimi"),
        (None, False, None),
    ],
)
def test_a_bare_start_takes_the_copilot_sign_in(
    monkeypatch: pytest.MonkeyPatch, before: str | None, signed_in: bool, expected: str | None
) -> None:
    """Kimi counts as soon as its program is there, so a real sign-in goes before it."""
    monkeypatch.setattr(copilot_harness_lists, "signed_in", lambda: signed_in)
    plan = None if before is None else cli._FirstRunPlan(harness=before, agent=None)

    picked = copilot_harness_lists._first_run(lambda: plan, cli)()

    assert (picked.harness if picked else None) == expected


@pytest.mark.parametrize(
    ("before", "own_provider", "signed_in", "expected"),
    [
        (None, None, True, "copilot"),
        ("codex", None, True, "codex"),
        # A credential of the agent's own family keeps the agent as it is.
        (None, object(), True, None),
        (None, None, False, None),
    ],
)
def test_a_bundled_agent_runs_on_the_copilot_sign_in(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    before: str | None,
    own_provider: object,
    signed_in: bool,
    expected: str | None,
) -> None:
    monkeypatch.setattr(copilot_harness_lists, "signed_in", lambda: signed_in)
    monkeypatch.setattr(
        "omnigent.onboarding.detected.effective_config_with_detected", lambda config: config
    )
    monkeypatch.setattr(
        "omnigent.onboarding.provider_config.first_available_provider",
        lambda _config, _family: own_provider,
    )

    assert copilot_harness_lists._brain_fallback(lambda _name: before, cli)("polly") == expected
    assert ("GitHub Copilot sign-in" in capsys.readouterr().err) is (expected == "copilot")


@pytest.mark.parametrize(
    ("installed", "token", "login", "expected"),
    [
        (True, True, False, True),
        (True, False, True, True),
        # The GitHub CLI's sign-in says nothing about a Copilot subscription.
        (True, False, False, False),
        (False, True, True, False),
    ],
)
@pytest.mark.parametrize("is_windows", [True, False])
def test_only_a_sign_in_meant_for_copilot_counts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    is_windows: bool,
    installed: bool,
    token: bool,
    login: bool,
    expected: bool,
) -> None:
    monkeypatch.setattr("omnigent.onboarding.copilot_cli_login.IS_WINDOWS", is_windows)
    monkeypatch.setattr(
        "omnigent.onboarding.copilot_auth.gh_cli_github_token", lambda *_args: "gh-token"
    )
    monkeypatch.setattr("omnigent.onboarding.copilot_auth.copilot_github_host", lambda: None)
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    if login:
        user = {"host": "https://github.com", "login": "octocat"}
        (tmp_path / "config.json").write_text(json.dumps({"lastLoggedInUser": user}))
    monkeypatch.setattr(
        "omnigent.onboarding.copilot_auth.copilot_sdk_installed", lambda: installed
    )
    monkeypatch.setattr(
        "omnigent.onboarding.copilot_auth.copilot_github_token_configured", lambda: token
    )

    assert copilot_harness_lists.signed_in() is expected


def test_the_resume_list_names_the_folder_of_a_copilot_terminal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    row = SimpleNamespace(id="conv_1", labels={"omnigent.wrapper": "copilot-native-ui"})
    assert _resume_picker._launch_state_for_row(row) is None

    recording = bridge.copilot_events_file(bridge.copilot_session_id_for_conversation("conv_1"))
    recording.parent.mkdir(parents=True)
    started = {"type": "session.start", "data": {"context": {"cwd": "/work/app"}}}
    recording.write_text(json.dumps(started) + "\n", encoding="utf-8")
    state = _resume_picker._launch_state_for_row(row)
    assert state is not None
    assert state.working_directory == "/work/app"

    recording.write_text('{"type": "session.start", "data": {}}\n', encoding="utf-8")
    assert _resume_picker._launch_state_for_row(row) is None


def _noted(text: str, *notes: str) -> Message:
    message = _user(text)
    message["content"] = [
        {"type": "input_text", "text": text},
        *(framework_text_notice_block(note) for note in notes),
    ]
    return message


async def test_the_servers_notes_reach_the_model_beside_the_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Who wrote, and that the host restarted: once, never as text that the person typed."""
    given: list[Any] = []
    executor = CopilotExecutor(github_token="fixture-token")
    send = _FakeSession.send_and_wait

    async def submit(session: Any, prompt: str, **options: Any) -> Any:
        given.append(await executor._sdk.prompt_hook({}, {}))
        return await send(session, prompt, **options)

    monkeypatch.setattr(_FakeSession, "send_and_wait", submit)
    answers = [[_ev("ASSISTANT_MESSAGE", content=text)] for text in ("one", "two")]
    state = _install_fake_copilot(monkeypatch, answers)
    history = [_noted("first", "from Ada", "the host restarted")]
    try:
        _ = [event async for event in executor.run_turn(history, [], "")]
        history += [{"role": "assistant", "content": "one"}, _user("second")]
        _ = [event async for event in executor.run_turn(history, [], "")]
    finally:
        await executor.close()

    assert given == [{"additionalContext": "from Ada\n\nthe host restarted"}, None]
    assert state["sent"] == ["first", "second"]


async def test_an_sdk_session_leaves_the_persons_mcp_servers_to_copilot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Copilot loads them by itself in this mode, unless the options name a set of servers."""
    state = _install_fake_copilot(monkeypatch, [[_ev("ASSISTANT_MESSAGE", content="done")]])
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        _ = [event async for event in executor.run_turn([_user("hi")], [], "")]
    finally:
        await executor.close()

    assert state["client_kwargs"][0]["mode"] == "coding-agent"
    [options] = state["create_kwargs"]
    assert set(options.get("mcp", {})) <= {"disabled_servers"}
