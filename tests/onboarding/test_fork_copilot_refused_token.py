"""A refused token of the ``copilot:`` settings is named, with the way out, in every form.

The token goes before ``copilot login``, so signing in again cannot help.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import copilot_modes, copilot_routes
from omnigent.inner import copilot_models
from omnigent.inner.executor import ExecutorError, TurnComplete
from omnigent.onboarding import copilot_refused_token as refused
from omnigent.onboarding.copilot_cli_login import COPILOT_LOGIN_HINT
from omnigent.runtime.launch_contributions import LaunchRequest, LaunchStage

TOKEN = "gho_example_stored_0001"
REFUSAL = "Authentication failed (401): Bad credentials"


@pytest.fixture(autouse=True)
def _stored_token(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """This host has a stored token and no other sign-in."""
    for name in ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "COPILOT_GH_HOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    settings = {"copilot": {"github_token_ref": "keychain:copilot"}}
    (tmp_path / "config.yaml").write_text(json.dumps(settings), encoding="utf-8")
    monkeypatch.setattr("omnigent.onboarding.secrets.load_secret", {"copilot": TOKEN}.get)


def _explained(message: str | None) -> bool:
    assert TOKEN not in (message or "")
    return refused.STORED_TOKEN_HINT in (message or "")


def test_the_hint_names_the_way_out() -> None:
    assert "omnigent setup" in refused.STORED_TOKEN_HINT
    assert "replace or remove" in refused.STORED_TOKEN_HINT


def test_a_refusal_is_noted_without_the_token(tmp_path: Path) -> None:
    mark = refused.stored_token_mark()

    text = refused.explain_refusal(f"{REFUSAL} {TOKEN}", mark)

    assert _explained(text) and "Bad credentials" in text
    assert refused.was_refused(mark)
    assert not refused.was_refused(refused.token_mark("another"))
    assert not refused.was_refused(None)
    notes = [path.read_text("utf-8") for path in (tmp_path / "data").iterdir() if path.is_file()]
    assert notes and TOKEN not in "".join(notes)
    refused.forget_refusal()
    assert not refused.was_refused(mark)


def test_an_old_note_does_not_count(monkeypatch: pytest.MonkeyPatch) -> None:
    mark = refused.stored_token_mark()
    assert mark
    refused.note_refusal(mark)
    monkeypatch.setattr(refused, "_NOTE_COUNTS_S", 0)
    assert not refused.was_refused(mark)


@pytest.mark.parametrize("message", ["429 Rate limit reached", "The model was not found."])
def test_another_failure_keeps_its_words(message: str) -> None:
    mark = refused.stored_token_mark()
    assert refused.explain_refusal(message, mark) == message
    assert not refused.was_refused(mark)


def test_an_unreadable_credential_store_keeps_the_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    def locked(_name: str) -> str:
        raise RuntimeError("locked")

    monkeypatch.setattr("omnigent.onboarding.secrets.load_secret", locked)
    assert refused.explain_token_refusal(REFUSAL, TOKEN) == REFUSAL


@pytest.mark.parametrize(("token", "explained"), [(TOKEN, True), ("agents-own", False)])
async def test_without_a_terminal(token: str, explained: bool) -> None:
    async def turn(*_args: Any) -> AsyncGenerator[Any, None]:
        yield ExecutorError(message=f"Failed to start copilot-sdk session: {REFUSAL}")

    executor: Any = SimpleNamespace(_github_token=token, _sdk=SimpleNamespace(hooks_missing=False))
    events = [event async for event in copilot_modes.wrap_run_turn(turn)(executor, [])]

    assert [_explained(event.message) for event in events] == [explained]
    assert refused.was_refused(refused.stored_token_mark()) is explained


@pytest.mark.parametrize(
    ("command", "agent_env", "explained"),
    [
        ("copilot --acp", {}, True),
        ("copilot --acp", {"GH_TOKEN": "agents-own"}, False),
        ("example --acp", {}, False),
    ],
)
async def test_over_acp(command: str, agent_env: dict[str, str], explained: bool) -> None:
    from omnigent._fork import copilot_acp_errors
    from omnigent.inner import acp_executor

    executor: Any = SimpleNamespace(
        _config=SimpleNamespace(command=command),
        _argv=command.split(),
        _queue=SimpleNamespace(error=None),
    )
    request = LaunchRequest(
        LaunchStage.AGENT_PROCESS, "acp", "acp", None, agent_env, executor=executor
    )
    copilot_routes.acp_spawn_contribution(request)

    async def turn(self: Any) -> AsyncGenerator[Any, None]:
        self._queue.error = REFUSAL if command.startswith("copilot") else None
        yield TurnComplete(response="") if self._queue.error else ExecutorError(message=REFUSAL)

    events = [e async for e in copilot_acp_errors._run_turn(turn, acp_executor)(executor)]

    assert [_explained(event.message) for event in events] == [explained]


@pytest.mark.parametrize(
    ("status", "launched", "explained"),
    [("failed", "session", True), ("failed", "another", False), ("idle", "session", False)],
)
async def test_in_the_terminal(
    monkeypatch: pytest.MonkeyPatch, status: str, launched: str, explained: bool
) -> None:
    from omnigent.harnesses.copilot_native.forwarder import _TerminalStatus

    monkeypatch.setattr(copilot_routes, "_terminal_tokens", {})
    native = "copilot-native"
    launch = copilot_routes.native_launch_contribution(
        LaunchRequest(LaunchStage.NATIVE_SESSION, native, native, launched, {})
    )
    assert launch is not None and launch.env["COPILOT_GITHUB_TOKEN"] == TOKEN
    posted: list[Any] = []

    async def post(_client: Any, *, session_id: str, terminal: Any) -> None:
        posted.append(terminal)

    await copilot_routes.explain_terminal_refusal(post, None)(
        None,
        session_id="session",
        terminal=_TerminalStatus(uuid="u", status=status, response_id="r", output=REFUSAL),
    )

    assert [(row.status, _explained(row.output)) for row in posted] == [(status, explained)]


async def test_the_model_list_names_the_way_out_and_clears_the_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mark = refused.stored_token_mark()
    monkeypatch.setattr(copilot_models, "_sdk_installed", lambda: True)
    monkeypatch.setattr(copilot_models, "_recent_failures", {})
    monkeypatch.setattr(copilot_models, "FAILURE_RETRY_AFTER_S", 0.0)

    async def refuse(*_args: object) -> list[dict[str, object]]:
        raise RuntimeError('{"kind":"http","status":401,"body":"Bad credentials"}')

    async def answer(*_args: object) -> list[dict[str, object]]:
        return [{"id": "gpt-5-mini"}]

    monkeypatch.setattr(copilot_models, "_list_with_client", refuse)
    rows, reason = await copilot_models.copilot_model_listing()
    assert rows is None and _explained(reason)
    assert COPILOT_LOGIN_HINT not in (reason or "")
    assert refused.was_refused(mark)

    monkeypatch.setattr(copilot_models, "_list_with_client", answer)
    rows, _reason = await copilot_models.copilot_model_listing()
    assert rows and not refused.was_refused(mark)
