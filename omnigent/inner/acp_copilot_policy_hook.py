"""Send every Copilot CLI (ACP) tool call to Omnigent's TOOL_CALL policies.

The Copilot CLI asks permission only for calls it does not treat as safe, so a
read-only command or a file read never reaches ``session/request_permission`` and
policies such as ``max_tool_calls_per_session`` miss it. ACP has no pre-tool hook,
but the CLI runs ``preToolUse`` hooks from ``<copilot home>/hooks`` and an ``ask``
decision turns the call into a permission request. This module installs one hook
file that answers ``ask`` only when ``OMNIGENT_ACP_ASK_ALL=1``, which the ACP spawn
env sets for a Copilot agent when the server enabled ``acp_policy.all_tools`` (see
:mod:`omnigent.inner.acp_policy_server_setting`); a runner started by an older server
falls back to the host's ``OMNIGENT_FEATURES=acp_policy_all_tools``. Every other
Copilot run ignores the file. The file lives under the spawn env's ``COPILOT_HOME``; a
Copilot launch that needs it but cannot write it is refused, and a launch with the
setting off removes it.

The request then carries the hook's reason in its title (``"view: <reason>"``); the
wrappers below strip it so policies see the plain tool name. Only the CLI's own
read-only tools, which it never asks about by itself, are approved without a card
when policies allow them; MCP tools, fetches and unknown tools keep their card.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import shlex
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from omnigent.inner import acp_policy_server_setting as server_setting
from omnigent.server.feature_flags import Feature, resolve_feature_flags

logger = logging.getLogger(__name__)

ASK_ALL_ENV = "OMNIGENT_ACP_ASK_ALL"
COPILOT_HOME_ENV = "COPILOT_HOME"
HOOK_FILE_NAME = "omnigent-ask-all.json"
# Executor attribute: whether its last spawn env set ASK_ALL_ENV.
_ASK_ALL_ATTR = "_omnigent_ask_all_tools"
HOOK_REASON = "omnigent policy check"
_TITLE_SUFFIX = f": {HOOK_REASON}"
_HOOK_TIMEOUT_SECONDS = 10
# The CLI's built-in tools it runs without asking; a policy ALLOW approves them without a card.
# Anything else (MCP tools of any kind, web fetches, unknown tools) still asks the user.
_READ_ONLY_KINDS = frozenset({"read", "search", "think"})
_BUILTIN_READ_ONLY_TOOLS = frozenset({"view", "glob", "grep", "think", "report_intent"})

_Params = dict[str, Any]  # type: ignore[explicit-any]
_Decision = tuple[bool, str | None]

_ASK = json.dumps({"permissionDecision": "ask", "permissionDecisionReason": HOOK_REASON})
_POWERSHELL = (
    f"if ($env:{ASK_ALL_ENV} -eq '1') {{ [Console]::In.ReadToEnd() | Out-Null; '{_ASK}' }}"
)
_BASH = f"cat >/dev/null; if [ \"${ASK_ALL_ENV}\" = 1 ]; then printf '%s' '{_ASK}'; fi"


class HookUnavailableError(RuntimeError):
    """Every Copilot CLI tool call must reach policies, but the hook file is not in place."""


def hook_file_content() -> str:
    """The hook file: answers ``ask`` for every tool call while the env var is set."""
    entry = {
        "type": "command",
        "powershell": _POWERSHELL,
        "bash": _BASH,
        "timeoutSec": _HOOK_TIMEOUT_SECONDS,
    }
    return json.dumps({"version": 1, "hooks": {"preToolUse": [entry]}}, indent=2) + "\n"


def is_copilot_command(command: str) -> bool:
    """Whether *command* launches the Copilot CLI, e.g. ``copilot --acp``."""
    try:
        argv = shlex.split(command, posix=os.name != "nt")
    except ValueError:
        return False
    if not argv:
        return False
    name = argv[0].strip("\"'").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name in ("copilot", "copilot.exe", "copilot.cmd", "copilot.bat")


def opted_in(environ: Mapping[str, str] | None = None) -> bool:
    """Whether every tool call goes to policies: the server's value, else the host's flag."""
    host_flag_on = resolve_feature_flags(environ).enabled(Feature.ACP_POLICY_ALL_TOOLS)
    return server_setting.resolve(host_flag_on, environ)


def copilot_home(environ: Mapping[str, str] | None = None) -> Path:
    """The Copilot CLI's config directory (``COPILOT_HOME`` or ``~/.copilot``)."""
    env = os.environ if environ is None else environ
    override = env.get(COPILOT_HOME_ENV)
    return Path(override) if override else Path.home() / ".copilot"


def ensure_hook_file(home: Path | None = None) -> Path | None:
    """Write the hook file when missing or different.

    :returns: Its path, or ``None`` when the folder is not writable.
    """
    path = (home or copilot_home()) / "hooks" / HOOK_FILE_NAME
    content = hook_file_content()
    try:
        if path.is_file() and path.read_text(encoding="utf-8") == content:
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    except OSError as exc:
        logger.warning("copilot policy hook: cannot write %s: %s", path, exc)
        return None
    return path


def remove_hook_file(home: Path) -> None:
    """Delete the hook file from *home* if present, so it does not linger after opt-out."""
    path = home / "hooks" / HOOK_FILE_NAME
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("copilot policy hook: cannot remove %s: %s", path, exc)


def prepare_spawn_env(
    env: dict[str, str], *, has_policies: bool, environ: Mapping[str, str] | None = None
) -> bool:
    """Set up a Copilot CLI spawn env for the policy hook.

    Passes the runner's ``COPILOT_HOME`` through so the CLI reads the hooks folder the
    file is written to. With the setting off the file is removed.

    :param env: The spawn env, updated in place.
    :param has_policies: Whether the session has a policy evaluator.
    :param environ: The runner's environment; ``None`` reads :data:`os.environ`.
    :returns: Whether every tool call asks (``OMNIGENT_ACP_ASK_ALL`` set).
    :raises HookUnavailableError: The setting is on but the hook file cannot be written.
    """
    source = os.environ if environ is None else environ
    if COPILOT_HOME_ENV not in env and source.get(COPILOT_HOME_ENV):
        env[COPILOT_HOME_ENV] = source[COPILOT_HOME_ENV]
    home = copilot_home(env)
    if not opted_in(source):
        remove_hook_file(home)
        return False
    if not has_policies:
        return False
    if ensure_hook_file(home) is None:
        raise HookUnavailableError(
            f"Cannot write the Copilot CLI policy hook under {home / 'hooks'}, so its tool "
            "calls would skip Omnigent policies. Make that folder writable, or turn off "
            "acp_policy.all_tools."
        )
    env[ASK_ALL_ENV] = "1"
    return True


def strip_hook_reason(params: _Params) -> tuple[_Params, bool]:
    """Remove the hook's reason from a permission request's title.

    :returns: ``(params, from_hook)``; *params* is a copy when the title changed.
    """
    request = params.get("toolCall")
    if not isinstance(request, dict):
        return params, False
    title = request.get("title")
    if not isinstance(title, str) or not title.endswith(_TITLE_SUFFIX):
        return params, False
    plain = title[: -len(_TITLE_SUFFIX)] or str(request.get("kind") or "tool")
    return {**params, "toolCall": {**request, "title": plain}}, True


def wrap_build_spawn_env(
    original: Callable[[Any], dict[str, str]],
) -> Callable[[Any], dict[str, str]]:
    """Make a Copilot agent's spawn env ask permission for every tool call."""

    @functools.wraps(original)
    def _build_spawn_env(self: Any) -> dict[str, str]:
        env = original(self)
        command = getattr(getattr(self, "_config", None), "command", "")
        ask_all = is_copilot_command(command) and prepare_spawn_env(
            env, has_policies=getattr(self, "_policy_evaluator", None) is not None
        )
        setattr(self, _ASK_ALL_ATTR, ask_all)
        return env

    return _build_spawn_env


def wrap_decide_permission(
    original: Callable[[Any, _Params], Awaitable[_Decision]],
) -> Callable[[Any, _Params], Awaitable[_Decision]]:
    """Name a hook-forced request plainly and let policy settle read-only ones."""

    @functools.wraps(original)
    async def _decide_permission(self: Any, params: _Params) -> _Decision:
        plain, from_hook = strip_hook_reason(params)
        # Only this executor's own hook may skip the card; any other hook's request keeps it.
        if not from_hook or not getattr(self, _ASK_ALL_ATTR, False):
            return await original(self, params)
        request = plain["toolCall"]
        evaluator = getattr(self, "_policy_evaluator", None)
        if (
            request.get("kind") not in _READ_ONLY_KINDS
            or request.get("title") not in _BUILTIN_READ_ONLY_TOOLS
            or evaluator is None
        ):
            return await original(self, plain)
        name, arguments = self._extract_tool_call(plain)
        try:
            verdict = await evaluator("PHASE_TOOL_CALL", {"name": name, "arguments": arguments})
            action = getattr(verdict, "action", None)
        except Exception as exc:  # noqa: BLE001 - a failed evaluation falls back to a card
            logger.warning("copilot policy hook: evaluation failed for %s: %s", name, exc)
            action = None
        if action == "POLICY_ACTION_DENY":
            return False, None
        if action in ("POLICY_ACTION_ASK", None):
            can_ask = (
                self._elicitation_handler is not None
                or self._elicitation_choice_handler is not None
            )
            return await self._ask_user(name, arguments, plain) if can_ask else (False, None)
        return True, None

    return _decide_permission
