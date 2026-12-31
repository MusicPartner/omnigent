"""Fork-owned wrappers that extend built-in policies to PowerShell, cmd and apply_patch.

Each wrapper evaluates the upstream handler on the original event and on derived
events, then returns the strictest verdict (DENY > ASK > ALLOW > abstain) with the
upstream verdict shape. Registered in ``omnigent/_fork/windows_policies.py``.
"""

from __future__ import annotations

import functools
import inspect
import logging
import ntpath
import re
import shlex
from collections.abc import Callable, Collection, Mapping
from typing import Any

from omnigent.policies.builtins._shell import SHELL_TOOLS, split_command_segments
from omnigent.policies.builtins.safety import CODEX_NATIVE_WRITE_TOOLS, apply_patch_targets
from omnigent.policies.session_workspace import relative_path_inside, workspace_root
from omnigent.policies.windows_host_dialect import (
    HOST_SHELL_TOOLS,
    marked_powershell,
    os_shell_dialect,
    os_shell_runs_powershell,
)
from omnigent.policies.windows_shell import (
    WINDOWS_SHELL_TOOLS,
    ShellAnalysis,
    analyze_command,
    to_posix_path,
    uses_powershell_syntax,
)
from omnigent.policies.windows_shell_writes import shell_write_targets

logger = logging.getLogger(__name__)

_Verdict = dict[str, Any] | None  # type: ignore[explicit-any]
_Event = dict[str, Any]  # type: ignore[explicit-any]
_Evaluator = Callable[..., Any]

_WINDOWS_DIR = re.compile(r"^[A-Za-z]:(?:[/\\]|$)|\\")
_DRIVE_LETTER = re.compile(r"^([A-Za-z]):")
_RANK = {"DENY": 3, "ASK": 2, "ALLOW": 1}
_PATCH_PROGRAMS = frozenset({"apply_patch", "applypatch"})
_PATCH_PATH_LINE = re.compile(
    r"^[ \t]*\*\*\*\s+(?:Add File|Update File|Delete File|Move to):\s*(?P<path>.+?)\s*$", re.M
)
# ``apply_patch`` run as a shell statement, e.g. ``apply_patch <<'EOF'`` or ``cd x && applypatch``.
_SHELL_PATCH_HEAD = re.compile(
    r"(?:^|[;&|(\n])\s*(?:\S*[\\/])?apply_?patch(?:\.exe)?(?=\s|<|$)", re.I
)
# ``git reset --hard @{u}`` discards commits like ``reset --hard origin/main``, which the
# upstream ``blast_radius`` rule does not see behind ``@{``. PowerShell keeps asking, as
# before ``@{u}`` was read as a revision; the Bash verdict is left as upstream gives it.
_RESET_HARD_TO_REVISION = re.compile(
    r"\bgit(?:\.exe)?\b(?=[^;|&\n]*\breset\b)(?=[^;|&\n]*--hard\b)[^;|&\n]*@\{", re.I
)
# Programs that only search or show files. With ``--pre`` and ``--hostname-bin`` rg runs another,
# and the shell can put these together, as in ``--pr{e,e}=sh``.
_SHOWS_FILES = re.compile(
    r"\s*(?:(?:[ef]?grep|cat|head|tail|wc|ls|get-content|select-string|select-object)"
    r"(?:\.exe)?(?:\s.*)?|rg(?:\.exe)?(?:\s(?!.*(?:--(?:pre|hostname-bin)\b|[$`{])).*)?)",
    re.I | re.S,
)
# cmd replaces ``%A%`` and ``!A!`` before it splits a command, and ``A`` may hold ``&``.
_CMD_SYNTAX = re.compile(r"[%^!]")
# The last form is what the PowerShell reader makes of ``2>&1``.
_TO_NO_FILE = re.compile(
    r"\d?>(?:&\d|[ \t]*(?:/dev/null|\$null))\b|'\d>'(?: ; 1)?(?=[ \t]*(?:;|$))"
)
_PATH_KEYS = ("path", "file_path", "notebook_path")
# Written to a derived write event when a patch names no path, so path guards fail closed.
_UNKNOWN_PATCH_PATH = "/"


def _rank(verdict: _Verdict) -> int:
    return 0 if verdict is None else _RANK.get(str(verdict.get("result")), 1)


def _strictest(current: _Verdict, candidate: _Verdict) -> _Verdict:
    return candidate if _rank(candidate) > _rank(current) else current


def _tool_call(event: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:  # type: ignore[explicit-any]
    if event.get("type") != "tool_call":
        return None
    data = event.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("name"), str):
        return None
    arguments = data.get("arguments")
    return data["name"], arguments if isinstance(arguments, dict) else {}


def _derived_event(event: Mapping[str, Any], name: str, arguments: dict[str, Any]) -> _Event:  # type: ignore[explicit-any]
    data = {**event["data"], "name": name, "arguments": arguments}
    return {**event, "target": name, "data": data}


def shell_command(arguments: Mapping[str, Any]) -> str | list[str] | None:  # type: ignore[explicit-any]
    """Return the command text or argv of a shell tool call, or ``None``."""
    for key in ("command", "cmd"):
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            return value
        if isinstance(value, list) and value and all(isinstance(part, str) for part in value):
            return value
    return None


def _is_patch_program(name: str) -> bool:
    return name.lower() in _PATCH_PROGRAMS


# The patch guard has historically recognised this spelling on non-PowerShell tools too.
_LEGACY_PATCH_PROGRAM = re.compile(
    r"\s*\$(?P<name>[a-z_]\w*)[ \t]*=[ \t]*(?P<quote>['\"])(?P<path>[\w.:/\\ -]+)(?P=quote)"
    r'[ \t]*(?:;|\r?\n)\s*&\s*(?P<quoted>"?)\$(?:\{(?P=name)\}|(?P=name))(?P=quoted)(?=\s|;|$)',
    re.I | re.ASCII,
)


def _shell_patch_text(arguments: Mapping[str, Any], *, powershell: bool) -> str | None:  # type: ignore[explicit-any]
    """Return the text of a shell call that runs ``apply_patch``, or ``None``."""
    command = shell_command(arguments)
    if command is None:
        return None
    parts = [command] if isinstance(command, str) else command
    if any(_SHELL_PATCH_HEAD.search(part) for part in parts):
        return "\n".join(parts)
    if powershell:
        statements = analyze_command(command, powershell=True).commands
        if any(_is_patch_program(statement.partition(" ")[0]) for statement in statements):
            return "\n".join(parts)
    for part in parts:
        program = _LEGACY_PATCH_PROGRAM.match(part)
        if program and _SHELL_PATCH_HEAD.fullmatch(ntpath.basename(program["path"])):
            return "\n".join(parts)
    return None


def _shell_patch_paths(event: Mapping[str, Any]) -> list[str] | None:  # type: ignore[explicit-any]
    """Return the paths of a shell statement that runs ``apply_patch``, or ``None``."""
    call = _tool_call(event)
    if call is None or call[0] not in SHELL_TOOLS | WINDOWS_SHELL_TOOLS:
        return None
    powershell = call[0] in WINDOWS_SHELL_TOOLS - SHELL_TOOLS or (
        call[0] in HOST_SHELL_TOOLS and os_shell_runs_powershell(event)
    )
    text = _shell_patch_text(call[1], powershell=powershell)
    if text is None:
        return None
    paths = list(dict.fromkeys(m.group("path") for m in _PATCH_PATH_LINE.finditer(text)))
    return paths or [_UNKNOWN_PATCH_PATH]


def _annotated(verdict: _Verdict, command: str) -> _Verdict:
    if verdict is None or not isinstance(verdict.get("reason"), str):
        return verdict
    return {**verdict, "reason": f"{verdict['reason']} (normalized from: {command[:200]!r})"}


def _command_text(command: str | list[str]) -> str:
    return command if isinstance(command, str) else " ".join(command)


def _gated_tool_name(tool: str, gated_tools: Collection[str]) -> str | None:
    """Pick the shell tool name a derived event uses, or ``None`` when the policy skips it."""
    if "Bash" in gated_tools:
        return "Bash"
    return tool if tool in gated_tools else None


def _shell_evaluator(
    evaluator: _Evaluator,
    gated_tools: Collection[str],
    *,
    disk_deny_reason: str | None,
    defer_path_heads: bool = False,
    strip_prefixes: bool = False,
    keep_drive: bool = False,
    ask_unanalysable: bool = True,
) -> _Evaluator:
    """Wrap a shell-gating evaluator so Windows command forms get the POSIX verdict.

    :param ask_unanalysable: ASK when part of the command cannot be analysed; off for a
        policy configured to never ask (``blast_radius(gate_pushes=False)``).
    """

    @functools.wraps(evaluator)
    def wrapped(event: _Event, *rest: Any) -> Any:  # type: ignore[explicit-any]
        verdict = evaluator(event, *rest)
        call = _tool_call(event)
        if call is None or call[0] not in SHELL_TOOLS | WINDOWS_SHELL_TOOLS:
            return verdict
        tool_name = _gated_tool_name(call[0], gated_tools)
        command = shell_command(call[1])
        if tool_name is None or command is None:
            return verdict
        dialect = os_shell_dialect(event) if call[0] in HOST_SHELL_TOOLS else None
        powershell = call[0] in WINDOWS_SHELL_TOOLS - SHELL_TOOLS or dialect is True
        # A mark adds the PowerShell reading: it takes nothing away that Bash rules find.
        marked = call[0] in HOST_SHELL_TOOLS and marked_powershell(event)

        def analyze(as_powershell: bool) -> ShellAnalysis:
            return analyze_command(
                command,
                powershell=as_powershell,
                skip_path_heads=defer_path_heads and not as_powershell,
                strip_prefixes=strip_prefixes,
                keep_drive=keep_drive,
            )

        try:
            analysis = analyze(powershell)
            if marked and not powershell:
                reading = analyze(True)
                _merge_powershell_reading(analysis, reading)
                analysis.unanalysable.extend(reading.unanalysable)
            elif (
                call[0] in HOST_SHELL_TOOLS and dialect is None and uses_powershell_syntax(command)
            ):
                # Unknown host shell and PowerShell syntax: read it both ways, the stricter wins.
                _merge_powershell_reading(analysis, analyze(True))
        except Exception:  # an analysis bug must not let the command through unchecked
            logger.exception("Windows shell analysis failed; asking instead")
            return _strictest(
                verdict,
                {
                    "result": "ASK",
                    "reason": "Could not check this shell command. Approve to run it?",
                },
            )
        if (
            (powershell or marked)
            and disk_deny_reason is not None
            and _RESET_HARD_TO_REVISION.search(_command_text(command))
        ):
            analysis.unanalysable.append(
                "git reset --hard to a revision like @{u} cannot be checked"
            )
        if not ask_unanalysable:
            analysis.unanalysable = []
        return _fold_analysis(
            verdict, evaluator, event, rest, tool_name, command, analysis, disk_deny_reason
        )

    return wrapped


def _merge_powershell_reading(analysis: ShellAnalysis, powershell: ShellAnalysis) -> None:
    """Add what a PowerShell reading derives; its own "cannot analyse" reasons are left out."""
    for found, extra in (
        (analysis.commands, powershell.commands),
        (analysis.disk_destruction, powershell.disk_destruction),
    ):
        found.extend(item for item in extra if item not in found)


def _fold_analysis(
    verdict: _Verdict,
    evaluator: _Evaluator,
    event: _Event,
    rest: tuple[Any, ...],
    tool_name: str,
    command: str | list[str],
    analysis: ShellAnalysis,
    disk_deny_reason: str | None,
) -> _Verdict:
    text = _command_text(command)
    # Each one also on its own: an open quote in one would hide the commands behind it.
    for line in dict.fromkeys([" ; ".join(analysis.commands), *analysis.commands]):
        if line and _rank(verdict) < _RANK["DENY"]:
            derived = _derived_event(event, tool_name, {"command": line})
            verdict = _strictest(verdict, _annotated(evaluator(derived, *rest), text))
    if disk_deny_reason is not None and analysis.disk_destruction:
        statement = analysis.disk_destruction[0]
        verdict = _strictest(
            verdict,
            {"result": "DENY", "reason": f"{disk_deny_reason} (irreversible: {statement!r})"},
        )
    if analysis.unanalysable:
        verdict = _strictest(
            verdict,
            {
                "result": "ASK",
                "reason": _unanalysable_reason(analysis.unanalysable),
            },
        )
    return verdict


_SHOWN_REASONS = 3


def _unanalysable_reason(problems: list[str]) -> str:
    """One readable approval reason: each problem once, the first few spelled out."""
    unique = list(dict.fromkeys(problems))
    shown = "; ".join(unique[:_SHOWN_REASONS])
    more = len(unique) - _SHOWN_REASONS
    suffix = f" (and {more} more)" if more > 0 else ""
    return f"Could not check this shell command: {shown}{suffix}. Approve to run it?"


def _wrap_factory(
    factory: Callable[..., Any],
    wrap_evaluator: Callable[[_Evaluator, dict[str, Any]], _Evaluator],  # type: ignore[explicit-any]
) -> Callable[..., Any]:
    """Wrap a policy factory: build the upstream evaluator, then wrap it with the bound options."""
    signature = inspect.signature(factory)

    @functools.wraps(factory)
    def wrapped(*args: Any, **kwargs: Any) -> Any:  # type: ignore[explicit-any]
        evaluator = factory(*args, **kwargs)
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        return wrap_evaluator(evaluator, dict(bound.arguments))

    return wrapped


def _configured_shell_tools(options: Mapping[str, Any]) -> frozenset[str]:  # type: ignore[explicit-any]
    configured = options.get("shell_tools")
    return frozenset(SHELL_TOOLS if configured is None else configured)


def _without_leading_searches(command: str) -> str:
    """What ``blast_radius`` judges: not a search pattern or path, if nothing else is run."""
    text = _TO_NO_FILE.sub(" ", command)
    try:
        programs = [shlex.join(shlex.split(part)) for part in split_command_segments(text)]
    except ValueError:  # also for syntax that the splitter does not read
        return command
    if ">" in text or _CMD_SYNTAX.search(text) or not all(map(_SHOWS_FILES.fullmatch, programs)):
        return command
    # Another shell may end a string earlier than Bash, and run what is behind it.
    for part in re.finditer(r"[^;|&\r\n(){}]+", text):
        if part[0].strip() and not _SHOWS_FILES.fullmatch(part[0]):
            return text[part.start() :]
    return ""


def _without_searches(evaluator: _Evaluator) -> _Evaluator:
    """``blast_radius`` finds words such as ``helm`` and ``deploy`` anywhere in a command."""

    @functools.wraps(evaluator)
    def wrapped(event: _Event, *rest: Any) -> Any:  # type: ignore[explicit-any]
        verdict = evaluator(event, *rest)
        call = _tool_call(event)
        command = shell_command(call[1]) if call else None
        if call is None or not isinstance(command, str) or _rank(verdict) <= _RANK["ALLOW"]:
            return verdict
        judged = _derived_event(event, call[0], {"command": _without_leading_searches(command)})
        # Never stricter than for the whole command.
        return verdict if _rank(evaluator(judged, *rest)) > _RANK["ALLOW"] else {"result": "ALLOW"}

    return wrapped


def wrap_blast_radius(factory: Callable[..., Any]) -> Callable[..., Any]:
    """Make ``blast_radius`` classify Windows shell forms and DENY disk destruction."""

    def wrap_evaluator(evaluator: _Evaluator, options: dict[str, Any]) -> _Evaluator:  # type: ignore[explicit-any]
        whole, without_searches = (
            _shell_evaluator(
                judge,
                SHELL_TOOLS,
                disk_deny_reason=str(options["deny_reason"]),
                # Upstream unwraps env/sudo/nohup itself; this reaches find -delete behind them.
                strip_prefixes=True,
                ask_unanalysable=bool(options["gate_pushes"]),
            )
            for judge in (evaluator, _without_searches(evaluator))
        )

        @functools.wraps(evaluator)
        def wrapped(event: _Event, *rest: Any) -> Any:  # type: ignore[explicit-any]
            call = _tool_call(event)
            command = shell_command(call[1]) if call else None
            # Seen here, because the reader of a cmd command takes ``^`` out.
            by_cmd = command is not None and _CMD_SYNTAX.search(_command_text(command))
            return (whole if by_cmd else without_searches)(event, *rest)

        return wrapped

    return _wrap_factory(factory, wrap_evaluator)


def wrap_shell_gate(
    factory: Callable[..., Any], *, defer_path_heads: bool = False, keep_drive: bool = False
) -> Callable[..., Any]:
    """Make a ``shell_tools``-configured gate (git, gh, glab, cd) see Windows shell forms.

    :param defer_path_heads: Leave Windows-path executables on POSIX tools to the
        upstream policy (GitLab already asks about every backslash path).
    :param keep_drive: Derive directory targets as ``/<drive>/...`` so drives stay distinct.
    """
    return _wrap_factory(
        factory,
        lambda evaluator, options: _shell_evaluator(
            evaluator,
            _configured_shell_tools(options),
            disk_deny_reason=None,
            defer_path_heads=defer_path_heads,
            keep_drive=keep_drive,
        ),
    )


def _windows_allowed_dirs(entry: str) -> list[str]:
    """Spell a Windows-form allowed directory like the derived ``/<drive>/...`` targets.

    The upstream policy also judges the raw command, so the entry is kept in the
    ``/C/...`` and ``C:/...`` spellings a Bash tool on Windows uses, with either
    drive-letter case.
    """
    if _WINDOWS_DIR.match(entry.strip()) is None:
        return [entry]
    derived = to_posix_path(entry, keep_drive=True)
    drive = _DRIVE_LETTER.match(entry.strip())
    if drive is None:
        return [derived]
    rest = entry.strip()[2:].replace("\\", "/").rstrip("/")
    spellings = [derived]
    for letter in (drive.group(1).upper(), drive.group(1).lower()):
        spellings.extend((f"/{letter}{rest}", f"{letter}:{rest or '/'}"))
    return list(dict.fromkeys(spellings))


def wrap_working_dir_gate(factory: Callable[..., Any]) -> Callable[..., Any]:
    """Make ``block_working_dir_changes`` see Windows shells and Windows-form ``allowed_dirs``.

    Drive-letter or backslash entries match the drive-qualified, case-insensitive targets
    the classifier derives, so other drives and sibling prefixes stay denied.
    """
    gated = wrap_shell_gate(factory, keep_drive=True)
    signature = inspect.signature(factory)

    @functools.wraps(factory)
    def wrapped(*args: Any, **kwargs: Any) -> Any:  # type: ignore[explicit-any]
        bound = signature.bind(*args, **kwargs)
        allowed = bound.arguments.get("allowed_dirs")
        if allowed:
            bound.arguments["allowed_dirs"] = [
                spelling for entry in allowed for spelling in _windows_allowed_dirs(entry)
            ]
        return gated(*bound.args, **bound.kwargs)

    return wrapped


def wrap_read_only_os(factory: Callable[..., Any]) -> Callable[..., Any]:
    """Make ``read_only_os`` deny ``apply_patch`` run by a shell like the tool of that name."""

    def wrap_evaluator(evaluator: _Evaluator, options: dict[str, Any]) -> _Evaluator:  # type: ignore[explicit-any]
        del options

        @functools.wraps(evaluator)
        def wrapped(event: _Event, *rest: Any) -> Any:  # type: ignore[explicit-any]
            if _shell_patch_paths(event) is not None:
                event = _derived_event(event, "Write", {})
            return evaluator(event, *rest)

        return wrapped

    return _wrap_factory(factory, wrap_evaluator)


def _forward_slash_paths(arguments: dict[str, Any]) -> dict[str, Any]:  # type: ignore[explicit-any]
    """Spell backslash paths with ``/`` unless they hold a ``..`` segment (kept for upstream)."""
    converted = dict(arguments)
    for key in _PATH_KEYS:
        value = converted.get(key)
        if isinstance(value, str) and "\\" in value:
            slashed = value.replace("\\", "/")
            if ".." not in slashed.split("/"):
                converted[key] = slashed
    return converted


def _workspace_relative_paths(event: _Event, arguments: dict[str, Any]) -> dict[str, Any]:  # type: ignore[explicit-any]
    """Spell absolute paths inside the session's recorded workspace as relative paths."""
    root = workspace_root(event)
    if root is None:
        return arguments
    converted = dict(arguments)
    for key in _PATH_KEYS:
        value = converted.get(key)
        relative = relative_path_inside(root, value) if isinstance(value, str) else None
        if relative is not None:
            converted[key] = relative
    return converted


def _spelled(event: _Event, path: str) -> str:  # type: ignore[explicit-any]
    """Spell one path as ``worktree_guard`` expects it: relative when inside the workspace."""
    return str(_forward_slash_paths(_workspace_relative_paths(event, {"path": path}))["path"])


def wrap_worktree_guard(factory: Callable[..., Any]) -> Callable[..., Any]:
    """Make ``worktree_guard`` accept in-tree ``\\`` paths and gate patch and shell writes.

    A write tool's, patch's or shell write's absolute path inside the session's workspace
    is judged like the equivalent relative path (Claude Code always sends absolute paths).
    """

    def wrap_evaluator(evaluator: _Evaluator, options: dict[str, Any]) -> _Evaluator:  # type: ignore[explicit-any]
        del options

        @functools.wraps(evaluator)
        def wrapped(event: _Event, *rest: Any) -> Any:  # type: ignore[explicit-any]
            call = _tool_call(event)
            if call is None:
                return evaluator(event, *rest)
            if call[0] in CODEX_NATIVE_WRITE_TOOLS:
                targets = apply_patch_targets(event["data"].get("arguments"))
                if not targets:
                    return evaluator(event, *rest)
                changes = [{"path": _spelled(event, path)} for path in targets]
                return evaluator(_derived_event(event, call[0], {"changes": changes}), *rest)
            command = (
                shell_command(call[1]) if call[0] in SHELL_TOOLS | WINDOWS_SHELL_TOOLS else None
            )
            if command is not None:
                # A shell write (redirection, Set-Content, cp) is judged like a Write tool.
                verdict = evaluator(event, *rest)
                for path in _shell_patch_paths(event) or shell_write_targets(command):
                    write = _derived_event(event, "Write", {"path": _spelled(event, path)})
                    verdict = _strictest(verdict, evaluator(write, *rest))
                return verdict
            arguments = _forward_slash_paths(_workspace_relative_paths(event, call[1]))
            return evaluator(_derived_event(event, call[0], arguments), *rest)

        return wrapped

    return _wrap_factory(factory, wrap_evaluator)


def wrap_ask_on_os_tools(evaluator: _Evaluator) -> _Evaluator:
    """Make ``ask_on_os_tools`` ASK for PowerShell-family shells."""

    @functools.wraps(evaluator)
    def wrapped(event: _Event, *rest: Any) -> Any:  # type: ignore[explicit-any]
        call = _tool_call(event)
        if call is None:
            return evaluator(event, *rest)
        name, arguments = call
        if name not in WINDOWS_SHELL_TOOLS - SHELL_TOOLS:
            return evaluator(event, *rest)
        command = shell_command(arguments)
        aliased = _derived_event(
            event, "Bash", {"command": "" if command is None else _command_text(command)}
        )
        verdict = evaluator(aliased, *rest)
        if verdict is not None and isinstance(verdict.get("reason"), str):
            reason = verdict["reason"].replace(
                f"call {aliased['data']['name']}(", f"call {name}(", 1
            )
            verdict = {**verdict, "reason": reason}
        return verdict

    return wrapped


def _with_updates_first(original: _Verdict, derived: _Verdict) -> _Verdict:
    """Strictest verdict; on a tie keep the one carrying state updates (only one is applied)."""
    if _rank(derived) != _rank(original):
        return _strictest(original, derived)
    if original is not None and original.get("state_updates"):
        return original
    return derived if derived is not None and derived.get("state_updates") else original


def wrap_shell_alias(factory: Callable[..., Any]) -> Callable[..., Any]:
    """Let rules written for ``Bash`` (CEL expressions, risk points) also judge other shells.

    A PowerShell-family or Codex shell call (``WINDOWS_SHELL_TOOLS``) is evaluated as itself
    and as the equivalent ``Bash`` call with POSIX-normalised command text; the stricter
    verdict wins.
    """

    def wrap_evaluator(evaluator: _Evaluator, options: dict[str, Any]) -> _Evaluator:  # type: ignore[explicit-any]
        del options

        @functools.wraps(evaluator)
        def wrapped(event: _Event, *rest: Any) -> Any:  # type: ignore[explicit-any]
            verdict = evaluator(event, *rest)
            call = _tool_call(event)
            if call is None or not (
                call[0] in WINDOWS_SHELL_TOOLS
                or (call[0] in HOST_SHELL_TOOLS and os_shell_runs_powershell(event))
            ):
                return verdict
            command = shell_command(call[1])
            if command is None:
                return verdict
            try:
                statements = analyze_command(command, powershell=True).commands
            except Exception:
                logger.exception("Windows shell analysis failed; judging the raw command")
                statements = []
            text = " ; ".join(statements) or _command_text(command)
            derived = _derived_event(event, "Bash", {**call[1], "command": text})
            return _with_updates_first(verdict, evaluator(derived, *rest))

        return wrapped

    return _wrap_factory(factory, wrap_evaluator)
