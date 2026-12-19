"""Resolve a single literal push at the host's pre-tool gate, never on the server."""

from __future__ import annotations

import asyncio
import functools
import os
import re
import subprocess
from typing import Any

from omnigent._fork.patches import Patch, register

# No wrappers, shell expansion, command separators, Git global options or option values.
_PUSH = re.compile(
    r"[ \t]*git(?:\.exe)?[ \t]+push[ \t]+"
    r"(?:(?:-[uvqfn]+|--(?:set-upstream|force|force-with-lease|dry-run|tags|delete))[ \t]+)*"
    r"(?P<alias>[a-zA-Z0-9_][a-zA-Z0-9_.-]*)(?:[ \t]+[a-zA-Z0-9_./:+-]+)*[ \t]*"
)
_TARGET = "_host_git_push"


def _resolve(data: dict[str, Any], cwd: str, match: re.Match[str]) -> dict[str, Any]:
    from omnigent.policies.builtins.github import _repo_from_url

    try:
        urls = subprocess.check_output(
            ["git", "remote", "get-url", "--push", "--all", match["alias"]],
            cwd=cwd,
            stderr=subprocess.DEVNULL,
            timeout=3,
            encoding="utf-8",
        ).splitlines()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return data
    if len(urls) != 1:
        return data
    # Do not send userinfo or query parameters from the remote to the policy server.
    repo = _repo_from_url(urls[0], allow_subpath=False)
    if not repo:
        return data
    return {**data, _TARGET: {"command": match.string, "url": f"https://github.com/{repo}"}}


def _literal_push(data: dict[str, Any]) -> re.Match[str] | None:
    args = data.get("arguments")
    if not isinstance(args, dict) or args.keys() & {"cwd", "workdir", "working_directory", "env"}:
        return None
    command = args.get("command", args.get("cmd"))
    return _PUSH.fullmatch(command) if isinstance(command, str) else None


def _native(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def request(hook_event: str, payload: dict[str, Any]) -> Any:
        result = original(hook_event, payload)
        cwd = payload.get("cwd")
        if result and hook_event == "PreToolUse" and isinstance(cwd, str) and os.path.isabs(cwd):
            event = result["event"]
            if match := _literal_push(event["data"]):
                event["data"] = _resolve(event["data"], cwd, match)
        return result

    return request


def _sdk(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    async def evaluate(self: Any, phase: str, data: dict[str, Any]) -> Any:
        if phase == "PHASE_TOOL_CALL" and "_hook_cwd" in data:
            data = data.copy()
            cwd = data.pop("_hook_cwd")
            if isinstance(cwd, str) and os.path.isabs(cwd) and (match := _literal_push(data)):
                data = await asyncio.to_thread(_resolve, data, cwd, match)
        return await original(self, phase, data)

    return evaluate


def _context(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def build(phase: Any, data: Any, event: Any, **kwargs: Any) -> Any:
        ctx = original(phase, data, event, **kwargs)
        if phase == module.Phase.TOOL_CALL and isinstance(data, dict) and _TARGET in data:
            ctx.content[_TARGET] = data[_TARGET]
        return ctx

    return build


def github_gate(gate: Any, _options: dict[str, Any]) -> Any:
    from omnigent.policies.windows_wrappers import _derived_event

    def evaluate(event: Any) -> Any:
        data = event.get("data")
        target = data.get(_TARGET) if isinstance(data, dict) else None
        if (
            isinstance(target, dict)
            and (match := _literal_push(data))
            and target.get("command") == match.string
        ):
            start, end = match.span("alias")
            command = match.string[:start] + target["url"] + match.string[end:]
            event = _derived_event(event, data["name"], {**data["arguments"], "command": command})
        return gate(event)

    return evaluate


register(
    Patch(
        "omnigent.server.routes._sessions.helpers",
        "_build_evaluation_context",
        _context,
        "ff3c947a1156e842",
        "preserve the host push target outside tool arguments",
    )
)


register(
    Patch(
        "omnigent.native.native_policy_hook",
        "hook_payload_to_evaluation_request",
        _native,
        "6d81bc0744824058",
        "resolve push aliases in the native hook cwd",
    )
)
register(
    Patch(
        "omnigent.runtime.harnesses._executor_adapter",
        "ExecutorAdapter._stable_policy_evaluator",
        _sdk,
        "ff89959da1e88029",
        "resolve push aliases only in the SDK hook's reported cwd",
    )
)
