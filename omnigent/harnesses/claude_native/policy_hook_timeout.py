"""Keep Claude Code from timing out a policy hook while an ASK waits (fork feature).

Upstream candidate: the ``PreToolUse`` and ``UserPromptSubmit`` evaluate-policy hooks
carry no ``timeout``, so Claude Code cancels them after its default (600 s) and treats
the cancelled hook as non-blocking: an ASK nobody has answered yet lets the tool run.
The ``PermissionRequest`` hook and the Codex policy hook already allow a full day.
"""

from __future__ import annotations

from typing import Any

# Above the hook's own HTTP wait (hook.py): the client gives up before Claude cancels it.
# The bridge derives the shared policy deadline (this timeout minus a one-minute margin)
# from this constant, so the hook, the relay curl and the Python fallback agree.
POLICY_HOOK_TIMEOUT_S = 86400 + 300
_POLICY_HOOK_EVENTS = ("PreToolUse", "UserPromptSubmit", "PostToolUse")
_POLICY_HOOK_MARKER = "evaluate-policy"


def _is_policy_hook(hook: dict[str, Any]) -> bool:
    parts = [hook.get("command"), *(hook.get("args") or [])]
    return any(isinstance(part, str) and _POLICY_HOOK_MARKER in part for part in parts)


def with_policy_hook_timeouts(settings: dict[str, Any]) -> dict[str, Any]:
    """
    Give every evaluate-policy command hook a timeout as long as the policy wait.

    :param settings: Claude Code settings from ``build_hook_settings``; edited in place.
    :returns: *settings*.
    """
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return settings
    for event in _POLICY_HOOK_EVENTS:
        for group in hooks.get(event) or []:
            for hook in group.get("hooks") or [] if isinstance(group, dict) else []:
                if isinstance(hook, dict) and _is_policy_hook(hook) and "timeout" not in hook:
                    hook["timeout"] = POLICY_HOOK_TIMEOUT_S
    return settings
