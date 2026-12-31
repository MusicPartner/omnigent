"""Resolve one literal push, alone or beside harmless statements, at the host's pre-tool gate.

Never on the server, which has neither the folder nor its Git configuration.
"""

from __future__ import annotations

import contextvars
import functools
import os
import re
import subprocess
from dataclasses import replace
from typing import Any

from omnigent._fork.patches import Patch, register

# What may stand beside the push. Nothing here can change the remote or the folder: only
# variables that do not affect either, literal values, echoes, logs, and Git reads that
# write no file.
# PowerShell would run an unquoted value as a command, so there it is quoted or a number.
_VARIABLE = r"(?:PYTHON\w*|LANG|LC_\w+|TERM|NO_COLOR|FORCE_COLOR|CI|GIT_TERMINAL_PROMPT)"
# Quotes of either shell are no quotes to cmd, so its operators stay out of the value.
_QUOTED = r"""(?:'[\w .,:;/+=@(){}\\-]*'|"[\w .,:;/+=@(){}-]*")"""
_POSIX_ASSIGNMENT = rf"{_VARIABLE}=(?:{_QUOTED}|[\w.,:/+-]+)"
_ASSIGNMENT = (
    rf"(?:\$(?i:env):{_VARIABLE}[ \t]*=[ \t]*(?:{_QUOTED}|\d+)"
    rf"|(?:export[ \t]+)?{_POSIX_ASSIGNMENT})"
)
_TO_NOWHERE = r"[ \t]+(?:2>&1|1>&2|[12*&]?>>?[ \t]*(?:\$null|/dev/null))"
_LOG = r"[\w./:\\-]+\.(?:log|txt|out|err)"
_TO_LOG = rf"[ \t]+[12*&]?>>?[ \t]*{_LOG}"
_END_OF_TEXT = r"(?:tail|head)(?:[ \t]+-(?:n[ \t]*)?\d+)?"
_SHORTENED = (
    rf"[ \t]*\|[ \t]*(?:{_END_OF_TEXT}"
    r"|(?i:select-object)[ \t]+-(?i:first|last)[ \t]+\d+|(?i:out-string))"
)
_SHOWN_LOG = rf"(?:{_END_OF_TEXT}|cat|(?i:get-content))[ \t]+{_LOG}(?:[ \t]+-(?i:tail)[ \t]+\d+)?"
_EXIT_CODE = r"\$(?:\?|LASTEXITCODE)"
_ECHO = rf"""echo[ \t]+(?:{_QUOTED}|"[\w .:=-]*{_EXIT_CODE}"|{_EXIT_CODE}|\w+)"""
_READ_ONLY_GIT = (
    r"git(?:\.exe)?[ \t]+(?:branch[ \t]+--show-current|remote[ \t]+-v"
    # No ``--output``, in any abbreviation: it writes a file.
    r"|(?:status|log|diff|show|rev-parse)(?:[ \t]+(?!--o(?!neline\b))[\w./:^~=+-]+)*)"
    rf"(?:{_TO_NOWHERE})*"
)
_HARMLESS = rf"(?:{_ASSIGNMENT}|{_READ_ONLY_GIT}|{_SHOWN_LOG}|{_ECHO})"
_THEN = r"[ \t]*(?:;|&&|\r?\n)[ \t\r\n]*"
# No wrappers, shell expansion, Git global options or option values in the one push.
_PUSH = re.compile(
    rf"[ \t]*(?:{_HARMLESS}{_THEN})*(?:{_POSIX_ASSIGNMENT}[ \t]+)*"
    r"(?P<push>git(?:\.exe)?[ \t]+push[ \t]+"
    r"(?:(?:-[uvqfn]+|--(?:set-upstream|force|force-with-lease|dry-run|tags|delete))[ \t]+)*"
    r"(?P<alias>[a-zA-Z0-9_][a-zA-Z0-9_.-]*)(?:[ \t]+[a-zA-Z0-9_./:+-]+)*)"
    rf"(?:{_TO_NOWHERE}|{_TO_LOG})*(?:{_SHORTENED})?(?:{_THEN}{_HARMLESS})*[ \t]*",
    re.ASCII,
)
# Codex's shell tool has the same name on every system, so it is not taken for PowerShell.
_POWERSHELL_TOOLS = frozenset({"PowerShell", "powershell", "pwsh"})
_TARGET = "_host_git_push"
# The values that Git reads as off.
_OFF = frozenset({"", "false", "no", "off", "0"})
# Settings that change where a push goes, whatever address it is given.
_REDIRECTS = frozenset({"url", "pushurl", "insteadof", "pushinsteadof", "path"})
_COMMAND_LINE_SETTING = re.compile(
    r"push\.(?:default|followtags|recursesubmodules)|submodule\.recurse"
    r"|remote\..+\.(?:url|pushurl|push|mirror)|url\..+\.(?:push)?insteadof"
    r"|include(?:if\..+)?\.path",
    re.DOTALL,
)
_SENDS_MORE = "git push with a setting that sends more, or elsewhere"


def _push_settings(alias: str, cwd: str) -> dict[str, str]:
    """The last value of each setting that decides what a push to *alias* sends."""
    remote = alias.replace(".", r"\.")
    names = (
        rf"^(remote\.{remote}\.(url|push|mirror)"
        r"|push\.(default|followtags|recursesubmodules)|submodule\.recurse)$"
    )
    listed = subprocess.run(
        ["git", "config", "-z", "--get-regexp", names],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=3,
        encoding="utf-8",
    )
    if listed.returncode != 1:  # 1: none is set
        listed.check_returncode()
    entries = (entry.partition("\n") for entry in listed.stdout.split("\0") if entry)
    # A name without any value is on. ``submodule.recurse`` and ``push.recurseSubmodules`` are one
    # setting to a push: the last of the two counts.
    return {
        name.rpartition(".")[2].removesuffix("submodules"): value if has else "true"
        for name, has, value in entries
    }


def _command_line_settings(options: list[str]) -> dict[str, str]:
    """The same settings from ``-c`` and ``--config-env`` among Git's global *options*."""
    from omnigent.policies.builtins.github import _GIT_GLOBAL_VALUE_OPTS

    settings: dict[str, str] = {}
    words = iter(options)
    for word in words:
        if word in _GIT_GLOBAL_VALUE_OPTS:
            option, entry = word, next(words, "")
        elif word.startswith("--config-env="):
            option, _, entry = word.partition("=")
        else:
            option, entry = word[:2], word[2:]
        if option == "--config-env":  # the value is in a variable that is not known here
            name, has, value = entry.rpartition("=")[0], "", ""
        elif option == "-c":
            name, has, value = entry.partition("=")
        else:
            continue
        if _COMMAND_LINE_SETTING.fullmatch(name.lower()):
            key = name.lower().rpartition(".")[2].removesuffix("submodules")
            settings[key] = value if has else "matching" if key == "default" else "true"
    return settings


def _sends_more(settings: dict[str, str], refs: list[str]) -> bool:
    """Whether *settings* make a push that names *refs* send others, or push a submodule."""
    if "push" in settings:
        return True
    if any(settings.get(name, "").lower() not in _OFF for name in ("mirror", "followtags")):
        return True
    # Submodules have remotes of their own.
    if settings.get("recurse", "").lower() not in {*_OFF, "check"}:
        return True
    return not refs and settings.get("default") == "matching"


def _sends_what_it_names(alias: str, arguments: list[str], cwd: str) -> bool:
    """Whether a push with *arguments* to *alias* sends the refs it names, to the remote only."""
    from omnigent.policies.builtins import github

    # The policy's own reading, so that both take the same words for refs.
    parsed = github._parse_git_push_args(arguments)
    if parsed is None:
        return False
    _remote, refs, flags = parsed
    settings = _push_settings(alias, cwd)
    if "--recurse-submodules" in flags:
        settings["recurse"] = "true"
    # Without an address there Git reads the remote from a file, which can name refs as well.
    if not settings.get("url") or _sends_more(settings, refs):
        return False
    if not refs:
        return True
    # The name of a local tag pushes that tag, and the policy would read it as a branch.
    tags = {f"refs/tags/{name}" for ref in refs for name in ref.lstrip("+").split(":") if name}
    found = subprocess.check_output(
        ["git", "for-each-ref", "--format=%(refname)", *tags],
        cwd=cwd,
        stderr=subprocess.DEVNULL,
        timeout=3,
        encoding="utf-8",
    )
    return tags.isdisjoint(found.splitlines())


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
        as_named = _sends_what_it_names(match["alias"], match["push"].split()[2:], cwd)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return data
    if len(urls) != 1 or not as_named:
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
    if not isinstance(command, str):
        return None
    if "*>" in command and data.get("name") not in _POWERSHELL_TOOLS:
        return None  # Bash reads the ``*`` as file names, which are then refs to push
    return _PUSH.fullmatch(command)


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


# The arguments and folder of the Bash call that Claude SDK's hook is judging.
_bash_call: contextvars.ContextVar[tuple[object, object]] = contextvars.ContextVar(
    "claude_sdk_bash_call", default=(None, None)
)


def _keep_bash_folder(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def install(self: Any, sdk: Any, options: Any) -> None:
        original(self, sdk, options)
        matcher = options.hooks["PreToolUse"][-1]
        [gate] = matcher.hooks

        async def gate_with_folder(payload: Any, tool_use_id: Any, context: Any) -> Any:
            call = payload if isinstance(payload, dict) else {}
            token = _bash_call.set((call.get("tool_input"), call.get("cwd")))
            try:
                return await gate(payload, tool_use_id, context)
            finally:
                _bash_call.reset(token)

        matcher.hooks = [gate_with_folder]

    return install


def _sdk(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    async def evaluate(self: Any, phase: str, data: dict[str, Any]) -> Any:
        import asyncio

        arguments, folder = _bash_call.get()
        # The same object: another call that this one causes has a folder of its own.
        if folder and phase == "PHASE_TOOL_CALL" and data.get("arguments") is arguments:
            data = {**data, "_hook_cwd": folder}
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


def github_gate(gate: Any) -> Any:
    def evaluate(event: Any) -> Any:
        data = event.get("data")
        target = data.get(_TARGET) if isinstance(data, dict) else None
        if (
            isinstance(target, dict)
            and (match := _literal_push(data))
            and target.get("command") == match.string
        ):
            # Judge the push alone: the policy would read a redirect as part of the refspec.
            start, end = match.span("alias")
            command = (
                match.string[match.start("push") : start]
                + target["url"]
                + match.string[end : match.end("push")]
            )
            arguments = {**data["arguments"], "command": command}
            event = {**event, "target": data["name"], "data": {**data, "arguments": arguments}}
        return gate(event)

    return evaluate


def _github_policy(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def github_policy(*args: Any, **kwargs: Any) -> Any:
        return github_gate(original(*args, **kwargs))

    return github_policy


def _tag_words(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def parse(args: list[str]) -> Any:
        parsed = original(args)
        if parsed is None:
            return None
        remote, refspecs, flags = parsed
        words = iter(refspecs)
        # Git reads ``tag v1`` as ``refs/tags/v1``.
        named = [
            f"refs/tags/{next(words, '')}"
            if word == "tag"
            else re.sub(r"^((?:[^:]*:)?\+?)tags/", r"\1refs/tags/", word)
            for word in words
        ]
        if any(_covers_tags(word.rpartition(":")[2].lstrip("+")) for word in named):
            flags = flags | {"--tags"}
        return remote, named, flags

    return parse


def _covers_tags(ref: str) -> bool:
    """Whether a pattern such as ``refs/*`` also names tags."""
    start, star, _ = ref.partition("*")
    return bool(star) and "refs/tags/".startswith(start)


def _mark_configured_push(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def classify(tokens: list[str]) -> Any:
        operation = original(tokens)
        if operation is None or operation.kind != "write":
            return operation
        subcommand = module._git_subcommand_index(tokens)
        settings = _command_line_settings(tokens[1:subcommand])
        parsed = module._parse_git_push_args(tokens[subcommand + 1 :])
        if settings.keys() & _REDIRECTS or _sends_more(settings, parsed[1] if parsed else []):
            return replace(operation, detail=_SENDS_MORE)
        return operation

    return classify


def _ask_for_configured_push(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def classify(command: str, _depth: int = 0) -> Any:
        operations = original(command, _depth)
        # Beside the push itself, so that a refused target or a force push stays refused.
        asked = [
            replace(operation, kind="unparseable")
            for operation in operations
            if operation.kind == "write" and operation.detail == _SENDS_MORE
        ]
        return [*operations, *asked]

    return classify


register(
    Patch(
        "omnigent.policies.builtins.github",
        "_classify_git",
        _mark_configured_push,
        "251e6a6a976baf66",
        "see ``-c`` and ``--config-env`` settings that make a push send more, or elsewhere",
    )
)
register(
    Patch(
        "omnigent.policies.builtins.github",
        "_classify_shell_command",
        _ask_for_configured_push,
        "a5ad36d62f7d43f1",
        "ask for a push that such a setting widens",
    )
)
register(
    Patch(
        "omnigent.policies.builtins.github",
        "_parse_git_push_args",
        _tag_words,
        "432a8a52b5183648",
        "see that ``tag <name>``, ``tags/<name>`` and ``refs/*`` push tags",
    )
)
register(
    Patch(
        "omnigent.policies.builtins.github",
        "github_policy",
        _github_policy,
        "0835f58c912c8e99",
        "judge a push alias as a push to the address the host resolved it to",
        layer=1,
    )
)

register(
    Patch(
        "omnigent.server.routes._sessions.helpers",
        "_build_evaluation_context",
        _context,
        "c3c891764e3e92ed",
        "preserve the host push target outside tool arguments",
    )
)


register(
    Patch(
        "omnigent.native.native_policy_hook",
        "hook_payload_to_evaluation_request",
        _native,
        "7be3b408b01a1707",
        "resolve push aliases in the native hook cwd",
    )
)
register(
    Patch(
        "omnigent.inner.claude_sdk_executor",
        "ClaudeSDKExecutor._install_bash_policy_hook",
        _keep_bash_folder,
        "f5f0f6d351c412ef",
        "keep the folder that Claude SDK reports for a Bash call",
    )
)
register(
    Patch(
        "omnigent.runtime.harnesses._executor_adapter",
        "ExecutorAdapter._stable_policy_evaluator",
        _sdk,
        "670e4a3bbace4a6e",
        "resolve push aliases only in the SDK hook's reported cwd",
    )
)
