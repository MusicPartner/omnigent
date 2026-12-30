"""Copilot in the fixed lists that upstream keeps for Claude Code and Codex.

Each list names the harnesses that have a function. Copilot has the function too, or gets the
missing part here.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
import json
from collections.abc import Callable, Set
from types import SimpleNamespace
from typing import Any

from omnigent._fork.copilot_native_launch import HARNESS as TERMINAL
from omnigent._fork.copilot_native_launch import replace_capabilities
from omnigent._fork.patches import Patch, register

HARNESS = "copilot"
_NATIVE = "copilot-native"
ACP = "acp"
_CLI = "omnigent.cli"
_MODES = "omnigent.native.permission_modes"
# Copilot has no option for a permission mode, so its first input sets it.
_LAUNCH_ARGS = {
    "manual": ["-i", "/permissions manual"],
    "assisted": ["-i", "/permissions assisted"],
    "plan": ["--mode", "plan", "-i", "/permissions manual"],
    "allow-all": ["-i", "/permissions allow-all"],
}
_MODE_CONCEPTS = {
    "manual": "manual",
    "assisted": "automatic",
    "plan": "read-only",
    "allow-all": "full-access",
}
_PROMPT = (
    "You are GitHub Copilot, running through Omnigent. "
    "Help the user with software engineering tasks."
)

# The composer's ``@`` mentions put a path in the message, and Copilot reads files by itself.
# A message that a person sends during a turn goes into it (``copilot_live_messages``).
replace_capabilities(harness=HARNESS, workspace_file_mentions=True, steering=True, live_queue=True)


def _with_copilot(original: frozenset[str], _module: Any) -> frozenset[str]:
    return original | {HARNESS}


class _RewindHarnesses(frozenset[str]):
    """Canonical harness names that also hold another spelling of one, e.g. ``acp:<slug>``.

    A session can store that spelling, which no fixed list can name.
    """

    def __contains__(self, harness: object) -> bool:
        from omnigent.harness_aliases import canonicalize_harness

        return super().__contains__(
            canonicalize_harness(harness) if isinstance(harness, str) else harness
        )

    def __or__(self, other: Set[Any]) -> _RewindHarnesses:
        return _RewindHarnesses(super().__or__(other))


def _with_chat_readers(original: frozenset[str], _module: Any) -> frozenset[str]:
    from omnigent._fork.copilot_commands import READS_THE_CHAT

    return _RewindHarnesses(original | READS_THE_CHAT)


def _with_the_terminal(original: frozenset[str], _module: Any) -> frozenset[str]:
    return original | {TERMINAL}


def _with_every_form(original: frozenset[str], _module: Any) -> frozenset[str]:
    """Add Copilot's SDK and terminal, and ``acp``, which is every ACP agent."""
    return original | {HARNESS, TERMINAL, ACP}


def signed_in() -> bool:
    """Whether a Copilot chat can start here with a sign-in that is meant for Copilot.

    A sign-in of the GitHub CLI does not count: it says nothing about a Copilot subscription.
    """
    from omnigent.onboarding import copilot_auth
    from omnigent.onboarding.copilot_cli_login import copilot_cli_login_present

    return copilot_auth.copilot_sdk_installed() and (
        copilot_auth.copilot_github_token_configured()
        or copilot_cli_login_present(copilot_auth.copilot_github_host())
    )


def _first_run(original: Callable[[], Any], module: Any) -> Any:
    """Take Copilot before Kimi, which counts as soon as its program is installed."""

    @functools.wraps(original)
    def pick() -> Any:
        plan = original()
        if (plan is None or plan.harness == "kimi") and signed_in():
            return module._FirstRunPlan(harness=HARNESS, agent=None)
        return plan

    return pick


def _brain_fallback(original: Callable[[str], str | None], module: Any) -> Any:
    """Run a bundled agent on Copilot when no other sign-in serves it."""

    @functools.wraps(original)
    def fallback(name: str) -> str | None:
        from omnigent.onboarding.configure_models import family_label
        from omnigent.onboarding.detected import effective_config_with_detected
        from omnigent.onboarding.provider_config import (
            first_available_provider,
            harness_family,
            load_config,
        )

        chosen = original(name)
        brain = module._bundled_agent_brain_harness(name)
        family = harness_family(brain) if brain else None
        if chosen is not None or family is None:
            return chosen
        try:
            config = effective_config_with_detected(load_config())
            if first_available_provider(config, family) is not None or not signed_in():
                return None
        except Exception:  # noqa: BLE001 - as upstream: the launch reports its own error
            return None
        module.click.echo(
            f"No {family_label(family)} credential is configured — {name}'s brain runs on "
            f"{brain} by default. Launching on the {HARNESS} harness instead, using your GitHub "
            f"Copilot sign-in. Add a {family_label(family)} credential anytime with: "
            f"{module.cli_invocation()} setup",
            err=True,
        )
        return HARNESS

    return fallback


def _restart_notice_in_content(original: Callable[..., Any], module: Any) -> Any:
    """Send the notice beside the message: new instructions would start a new conversation."""

    @functools.wraps(original)
    async def apply(self: Any, session_id: str, harness: str | None, body: dict[str, Any]) -> Any:
        if harness == HARNESS:
            return await original(self, session_id, "claude-sdk", body)
        if harness not in (TERMINAL, ACP):
            return await original(self, session_id, harness, body)
        from omnigent._fork.copilot_native_notices import is_command, keep_for_prompt

        if is_command(body):
            return body, None  # the notice waits for a message that the model gets
        noted = functools.partial(original, self, session_id, "claude-native", body)
        return await (
            noted() if harness == ACP else keep_for_prompt(session_id, body, add_notice=noted)
        )

    return apply


def _end_of_delivery(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    async def observe(
        self: Any, session_id: str, harness: str | None, event: dict[str, Any], **options: Any
    ) -> None:
        if harness == TERMINAL:
            from omnigent._fork.copilot_native_notices import note_delivery

            note_delivery(session_id, event)
        await original(self, session_id, harness, event, **options)

    return observe


def _start_folder(original: Callable[[Any], Any], module: Any) -> Any:
    """Name the folder that a Copilot terminal on this computer started in."""

    @functools.wraps(original)
    def launch_state(row: Any) -> Any:
        from omnigent._fork.copilot_import import recorded_id
        from omnigent._wrapper_labels import COPILOT_NATIVE_WRAPPER_VALUE
        from omnigent.harnesses.copilot_native import bridge

        labels = getattr(row, "labels", None) or {}
        if labels.get(module._CLAUDE_NATIVE_WRAPPER_LABEL_KEY) != COPILOT_NATIVE_WRAPPER_VALUE:
            return original(row)
        recording = bridge.copilot_events_file(recorded_id(row.id))
        try:
            with recording.open(encoding="utf-8") as lines:
                folder = json.loads(next(lines))["data"]["context"]["cwd"]
        except (OSError, ValueError, KeyError, TypeError, StopIteration):
            return None
        return SimpleNamespace(working_directory=folder) if isinstance(folder, str) else None

    return launch_state


for _patch in (
    Patch(
        _CLI,
        "_OS_ENV_HARNESSES",
        _with_copilot,
        None,
        "a chat with Copilot has the Files panel and Omnigent's file tools",
    ),
    Patch(
        _CLI,
        "_DEFAULT_HARNESS_PROMPTS",
        lambda original, _module: {**original, HARNESS: _PROMPT},
        None,
        "name GitHub Copilot in the instructions of a chat started from the command line",
    ),
    Patch(
        _CLI,
        "_pick_first_run_harness",
        _first_run,
        "42208d125aba7b23",
        "a bare `omni` starts Copilot when that is what the person signed in to",
    ),
    Patch(
        _CLI,
        "_bundled_agent_brain_harness_fallback",
        _brain_fallback,
        "ff2db1e3264c5263",
        "run a bundled agent on Copilot when that is what the person signed in to",
    ),
    Patch(
        "omnigent.util.reasoning_effort",
        "COPILOT_EFFORTS",
        lambda _original, module: module.COPILOT_NATIVE_EFFORTS,
        None,
        "SDK 2 takes every effort of the CLI; the account's model list limits each model",
    ),
    Patch(
        "omnigent.runtime.host_restart",
        "_NOTICE_HARNESSES",
        _with_every_form,
        None,
        "tell Copilot and ACP agents that their host restarted",
    ),
    Patch(
        "omnigent.runtime.host_restart",
        "HostRestartNotices.apply",
        _restart_notice_in_content,
        "c24b377d4cc645ee",
        "tell Copilot beside the message, where its prompt hook reads it",
    ),
    Patch(
        "omnigent.runtime.host_restart",
        "HostRestartNotices.observe",
        _end_of_delivery,
        "707f046487a05633",
        "forget who wrote a message that did not reach Copilot's terminal",
    ),
    Patch(
        "omnigent.server.message_sender",
        "_NOTICE_HARNESSES",
        _with_every_form,
        None,
        "tell Copilot and ACP agents who wrote a message in a shared session",
    ),
    Patch(
        "omnigent.server.project_text_refresh",
        "PUSH_HARNESSES",
        _with_the_terminal,
        None,
        "a running Copilot terminal gets a project's changed text with its next prompt",
    ),
    Patch(
        "omnigent.repl._resume_picker",
        "_launch_state_for_row",
        _start_folder,
        "f7ce8545c1a42516",
        "show the folder of a Copilot terminal in the resume list, and warn when it is another",
    ),
    Patch(
        _MODES,
        "PERMISSION_LAUNCH_ARGS",
        lambda original, _module: {**original, _NATIVE: _LAUNCH_ARGS},
        None,
        "start a Copilot terminal in a chosen permission mode",
    ),
    Patch(
        _MODES,
        "APPROVAL_SKIPPING_PERMISSION_MODES",
        lambda original, _module: original | {"allow-all"},
        None,
        "Copilot's allow-all skips approval, so a created or scheduled session is refused it",
    ),
    Patch(
        _MODES,
        "PERMISSION_MODE_CONCEPTS",
        lambda original, _module: {**original, _NATIVE: _MODE_CONCEPTS},
        None,
        "a sub-agent on another harness inherits the closest match to Copilot's mode",
    ),
    Patch(
        _MODES,
        "AUTOMATIC_REVIEW_PERMISSION_MODES",
        lambda original, _module: {**original, _NATIVE: "assisted"},
        None,
        "Copilot's own reviewer answers approvals in its assisted mode",
    ),
    Patch(
        _MODES,
        "MANUAL_REVIEW_PERMISSION_MODES",
        lambda original, _module: {**original, _NATIVE: "manual"},
        None,
        "name Copilot's manual mode, because its own default can be another one",
    ),
    Patch(
        "omnigent.server.scheduled.harness_settings",
        "_INHERITED_MODE_HARNESSES",
        # Copilot keeps its mode as labels, and no other ACP agent has one.
        lambda original, _module: original | {_NATIVE, HARNESS, "acp"},
        None,
        "a session that Copilot starts can take its creator's mode",
    ),
    Patch(
        "omnigent.server.routes.sessions.routes_core",
        "_REWIND_HARNESSES",
        _with_chat_readers,
        None,
        "/rewind works on every harness whose chat Omnigent reads",
    ),
):
    register(_patch)
