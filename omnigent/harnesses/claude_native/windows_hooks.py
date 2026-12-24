"""Windows-only Claude Code hook command builders for the native bridge.

Native Windows has no portable equivalent of the POSIX hook pipelines, so
these commands invoke the stdlib hook scripts directly instead.
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import os
import runpy
import shlex
import sys
import traceback
from pathlib import Path
from typing import Any

from omnigent.harnesses.claude_native.memory_permission_hook import (
    RELAY_PATH as _MEMORY_PERMISSION_RELAY_PATH,
)
from omnigent.native.shell import shell_join

logger = logging.getLogger(__name__)

_STDERR_REDIRECT = "2>>"
_TMPDIR_PIN_PREFIX = "TMPDIR="
_STATUS_LINE_PREFIX = "p=$(cat); printf '%s' \"$p\" > "
# The chained command sits on its own lines inside a subshell.
_STATUS_LINE_CHAIN = "; printf '%s' \"$p\" | (\n"
_STATUS_LINE_CHAIN_END = "\n)"
_MESSAGE_DISPLAY_PREFIX = "p=$(cat | tr -d"
# Claude waits for this hook at every text chunk. Run as a file it needs the standard
# library only; ``-m`` would import the omnigent package first.
_MESSAGE_DISPLAY_SCRIPT = Path(__file__).with_name("message_display_hook.py")
# The managed-memory permission hook is a curl call to this relay path with no Python form.
_MEMORY_PERMISSION_MODULE = "omnigent.harnesses.claude_native.memory_permission_hook"
# POSIX-shell constructs that have no Windows transport.
_POSIX_SHELL_MARKERS = ("curl ", "sh -c", "[ ", "/dev/null", "$(cat")
_SHELL_OPERATORS = frozenset({";", "&&", "||", "|", ")", "}"})
# Optimization-only POSIX guards: the context hook's missing-file short-circuit, which the
# wrapped Python hook handles itself, and the policy allow-cache wrapper
# (omnigent.native.policy_allow_cache). Only that wrapper acts on the allow window, so on
# Windows the hook asks the server at every tool call, also inside the window.
_CONTEXT_GUARD_PREFIX = "if [ ! -e "
_CONTEXT_GUARD_END = "; exit 0; fi; "
# An advisory hook ends its shell command with this, so a failure never blocks the event.
_ADVISORY_SUFFIX = " || :"
_ADVISORY_OPTION = "--advisory"
# The config edit guard keeps the session's own PATH here, for the chained status line.
_SESSION_PATH_SAVE = '_omnigent_session_path="$PATH"; '
_SESSION_PATH_RESTORE = 'PATH="$_omnigent_session_path"; export PATH; '
_ALLOW_CACHE_MARKER = "policy_allow_until"
_ALLOW_CACHE_BODY_START = "\nfi\n{ "
_ALLOW_CACHE_BODY_END = "; }"
# The tool-observer hook posts to the relay with curl, then execs its Python command.
_OBSERVER_GUARD_PREFIX = "if [ -r "
_OBSERVER_GUARD_END = "\nexit 0; fi; exec "


def status_line_command(python: str, bridge_dir: Path, chain_command: str | None) -> str:
    """Build the Windows ``statusLine`` hook command.

    :param python: Python executable to run the hook module with.
    :param bridge_dir: Bridge directory passed to the hook as ``--bridge-dir``.
    :param chain_command: User's globally-configured statusLine command, if
        any. Base64-encoded into ``--chain-b64`` so the hook module can chain
        to it after capturing Claude's stdin.
    :returns: Shell-joined command string.
    """
    status_parts = [
        python.replace("\\", "/"),
        "-I",
        "-X",
        "utf8",
        "-m",
        "omnigent.harnesses.claude_native.status",
        "--bridge-dir",
        str(bridge_dir).replace("\\", "/"),
    ]
    if chain_command is not None:
        chain_b64 = base64.b64encode(chain_command.encode("utf-8")).decode("ascii")
        status_parts.extend(["--chain-b64", chain_b64])
    return shell_join(status_parts, consumer="posix")


def status_shell_command(command: str) -> list[str]:
    """Use Claude's Git Bash consumer when chaining a Windows status line."""
    configured = os.environ.get("CLAUDE_CODE_GIT_BASH_PATH")
    candidates = [configured] if configured else []
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        root = os.environ.get(variable)
        if root:
            candidates.extend(
                [
                    str(Path(root) / "Git" / "bin" / "bash.exe"),
                    str(Path(root) / "Programs" / "Git" / "bin" / "bash.exe"),
                ]
            )
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return [candidate, "-c", command]
    raise FileNotFoundError("Claude status-line chaining requires Git Bash")


def command_hook(
    parts: list[str], *, stderr_file: Path | None = None, advisory: bool = False
) -> dict[str, object]:
    """Transport a generated command through Claude's literal argument array.

    :param advisory: With *stderr_file*, report success whatever the hook does.
    """
    if stderr_file is None:
        return {"type": "command", "command": parts[0], "args": ["-X", "utf8", *parts[1:]]}
    # The canonical caller supplies Python -I -m MODULE and its arguments.
    return {
        "type": "command",
        "command": parts[0],
        "args": [
            "-X",
            "utf8",
            "-I",
            "-m",
            __name__,
            *([_ADVISORY_OPTION] if advisory else []),
            "--stderr",
            str(stderr_file),
            "--",
            *parts[3:],
        ],
    }


def _module_invocation(tokens: list[str]) -> tuple[int, int] | None:
    """Locate the last ``python -I -m omnigent.* ...`` invocation in *tokens*.

    :param tokens: POSIX-split hook command.
    :returns: ``(start, end)`` token indexes of the python executable and the end of the
        module arguments (excluding a trailing ``2>> FILE``), or ``None`` when absent or
        followed by unrecognized shell syntax.
    """
    for index in range(len(tokens) - 2, 1, -1):
        if tokens[index - 1 : index + 1] != ["-I", "-m"] or not tokens[index + 1].startswith(
            "omnigent."
        ):
            continue
        end = len(tokens)
        if _STDERR_REDIRECT in tokens[index + 1 :]:
            end = tokens.index(_STDERR_REDIRECT, index + 1)
            if end != len(tokens) - 2:
                return None
        arguments = tokens[index + 1 : end]
        if any(token in _SHELL_OPERATORS or token.endswith(";") for token in arguments):
            return None
        return index - 2, end
    return None


# The POSIX policy hook passes its shell-measured start time (``date +%s``) as this
# option. An argv hook has no shell to expand it, and there is no curl relay hop on
# Windows, so the Python hook's own start time is the equivalent deadline origin.
_HOOK_STARTED_OPTION = "--hook-started-at"


def _without_option(parts: list[str], option: str) -> list[str]:
    """Return *parts* without the ``option VALUE`` pair."""
    if option not in parts[:-1]:
        return parts
    at = parts.index(option)
    return [*parts[:at], *parts[at + 2 :]]


def _supported_prefix(command: str, prefix: list[str]) -> bool:
    """Whether *prefix* only pins ``TMPDIR`` or pipes stdin into a relay fallback."""
    if len(prefix) >= 2 and prefix[-2] == "env" and prefix[-1].startswith(_TMPDIR_PIN_PREFIX):
        prefix = prefix[:-2]
    return not prefix or (prefix[-1] == "|" and "curl " in command)


def _without_launch_path(command: str) -> str:
    """Drop the launch PATH a hook command sets: an argv hook names its program in full."""
    from omnigent.harnesses.claude_native.bridge import _with_launch_path

    return command.removeprefix(_with_launch_path(""))


def _strip_posix_guards(command: str) -> str:
    """Remove the POSIX-only guard wrappers whose Python hook already covers them."""
    if _ALLOW_CACHE_MARKER in command:
        _, found, body = command.rpartition(_ALLOW_CACHE_BODY_START)
        if found and body.endswith(_ALLOW_CACHE_BODY_END):
            return body[: -len(_ALLOW_CACHE_BODY_END)]
    if command.startswith(_OBSERVER_GUARD_PREFIX):
        _, found, rest = command.partition(_OBSERVER_GUARD_END)
        if found:
            return rest
    if command.startswith(_CONTEXT_GUARD_PREFIX):
        _, found, rest = command.partition(_CONTEXT_GUARD_END)
        if found:
            return rest
    return command


def _rewrite_command_hook(entry: dict[str, Any], python: str, bridge_dir: Path) -> dict[str, Any]:
    """Return the Windows argv form of one POSIX command hook, or *entry* unchanged."""
    command = entry.get("command")
    if not isinstance(command, str) or "args" in entry:
        return entry
    command = _strip_posix_guards(_without_launch_path(command))
    advisory = command.endswith(_ADVISORY_SUFFIX)
    command = command.removesuffix(_ADVISORY_SUFFIX)
    extras = {key: value for key, value in entry.items() if key not in ("type", "command")}
    if command.startswith(_MESSAGE_DISPLAY_PREFIX):
        parts = [python, "-I", str(_MESSAGE_DISPLAY_SCRIPT), "--bridge-dir", str(bridge_dir)]
        return {**command_hook(parts), **extras}
    if _MEMORY_PERMISSION_RELAY_PATH in command:
        parts = [python, "-I", "-m", _MEMORY_PERMISSION_MODULE, "--bridge-dir", str(bridge_dir)]
        return {**command_hook(parts), **extras}
    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = []
    located = _module_invocation(tokens)
    if located is None or not _supported_prefix(command, tokens[: located[0]]):
        if any(marker in command for marker in _POSIX_SHELL_MARKERS):
            logger.warning("No Windows rewrite for POSIX-only Claude hook command: %s", command)
        return entry
    start, end = located
    parts = _without_option([python, *tokens[start + 1 : end]], _HOOK_STARTED_OPTION)
    for index, token in enumerate(parts[:-1]):
        if token == "--bridge-dir":
            parts[index + 1] = str(bridge_dir)
    stderr_file = Path(tokens[end + 1]) if end < len(tokens) else None
    return {**command_hook(parts, stderr_file=stderr_file, advisory=advisory), **extras}


# Gate events: a hook that fails to start is non-blocking, so the tool would run unchecked.
_FAIL_CLOSED_EVENTS = frozenset({"PreToolUse", "PermissionRequest", "UserPromptSubmit"})


def _require_windows_gate(event: str, entry: Any) -> None:
    """Raise when a policy/approval gate hook still needs a POSIX shell after the rewrite."""
    if not isinstance(entry, dict) or "args" in entry:
        return
    command = entry.get("command")
    if isinstance(command, str):
        shortened = command if len(command) <= 120 else command[:117] + "..."
        raise RuntimeError(
            f"Claude {event} hook cannot run on Windows (no argv rewrite for POSIX command "
            f"{shortened!r}); refusing to launch with an ungated {event} hook."
        )


def rewrite_status_line(
    status_line: dict[str, Any], python: str, bridge_dir: Path
) -> dict[str, Any]:
    """Return the Windows form of the POSIX ``statusLine`` shim, or it unchanged.

    :param status_line: A ``statusLine`` settings object.
    :param python: Python executable the hook must run.
    :param bridge_dir: Bridge directory the shim captures into.
    """
    command = status_line.get("command")
    if not isinstance(command, str):
        return status_line
    command = _without_launch_path(command.removeprefix(_SESSION_PATH_SAVE))
    if not command.startswith(_STATUS_LINE_PREFIX):
        return status_line
    chain_command: str | None = None
    chain_at = command.find(_STATUS_LINE_CHAIN)
    if chain_at >= 0 and command.endswith(_STATUS_LINE_CHAIN_END):
        chain_command = command[
            chain_at + len(_STATUS_LINE_CHAIN) : -len(_STATUS_LINE_CHAIN_END)
        ].removeprefix(_SESSION_PATH_RESTORE)
    return {**status_line, "command": status_line_command(python, bridge_dir, chain_command)}


def windows_hook_settings(
    settings: dict[str, Any], *, python: str, bridge_dir: Path
) -> dict[str, Any]:
    """Rewrite finished POSIX Claude hook settings into native-Windows transports.

    Each command hook that runs ``python -I -m omnigent.<module> ...`` (optionally with a
    ``TMPDIR`` pin, a ``2>> FILE`` stderr redirect, or a curl relay that falls back to
    that command) becomes the literal-argv form from :func:`command_hook`; the
    MessageDisplay appender, the managed-memory permission relay call and the
    ``statusLine`` shim are replaced by their Windows builders. The context-hook
    missing-file guard and the policy allow-cache wrapper are
    dropped, as is the launch ``PATH`` prefix: their Python hooks (``startup-context``/
    ``framework-context``/``instructions-update``/``evaluate-policy``) handle those cases
    themselves. Hook timeouts and other keys are
    preserved. Commands that need a POSIX
    shell and are not one of those shapes (for example other curl
    relays) are left unchanged and logged, so they do not work on Windows until a
    rewrite is added. For the ``PreToolUse``, ``PermissionRequest`` and ``UserPromptSubmit``
    gates an unconverted command raises ``RuntimeError`` instead, because a hook that fails
    to start is non-blocking and the tool would run unchecked. *settings* is not mutated.

    :param settings: Output of ``build_hook_settings``.
    :param python: Python executable the hooks must run, e.g. ``"C:/venv/Scripts/python.exe"``.
    :param bridge_dir: Bridge directory the hooks were generated for.
    :returns: A new settings dict with Windows hook entries.
    """
    rewritten: dict[int, dict[str, Any]] = {}

    def rewrite(entry: Any, event: str) -> Any:
        if not isinstance(entry, dict):
            return entry
        if id(entry) not in rewritten:
            rewritten[id(entry)] = _rewrite_command_hook(entry, python, bridge_dir)
        if event in _FAIL_CLOSED_EVENTS:
            _require_windows_gate(event, rewritten[id(entry)])
        return rewritten[id(entry)]

    result = dict(settings)
    hooks = settings.get("hooks")
    if isinstance(hooks, dict):
        result["hooks"] = {
            event: [
                {**group, "hooks": [rewrite(entry, event) for entry in group["hooks"]]}
                if isinstance(group, dict) and isinstance(group.get("hooks"), list)
                else group
                for group in groups
            ]
            for event, groups in hooks.items()
        }
    status_line = settings.get("statusLine")
    if isinstance(status_line, dict):
        result["statusLine"] = rewrite_status_line(status_line, python, bridge_dir)
    return result


def _log_unavailable_exit_code(error: OSError) -> int:
    """Exit code when the stderr log cannot be opened: 2 blocks a gate event, else 1.

    Claude treats exit 1 as a non-blocking error, so a gate would let the tool run
    unchecked. The event comes from the hook input Claude writes to stdin.
    """
    try:
        payload = json.load(sys.stdin)
    except (OSError, ValueError):
        payload = None
    event = payload.get("hook_event_name") if isinstance(payload, dict) else None
    blocking = event in _FAIL_CLOSED_EVENTS
    action = "blocking this request" if blocking else "skipping the hook"
    print(f"omnigent hook: cannot open its log ({error}); {action}", file=sys.stderr)
    return 2 if blocking else 1


def main(argv: list[str] | None = None) -> None:
    """Append stderr while retaining the target module's stdio and exit status."""
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == [_ADVISORY_OPTION]:
        with contextlib.suppress(SystemExit):
            main(args[1:])
        return
    if len(args) < 4 or args[0] != "--stderr" or args[2] != "--":
        raise SystemExit("Expected --stderr FILE -- MODULE [ARGS]")
    module = args[3]
    sys.argv = [module, *args[4:]]
    try:
        log = open(args[1], "a", encoding="utf-8")  # noqa: SIM115 - closed by the with below
    except OSError as error:
        raise SystemExit(_log_unavailable_exit_code(error)) from None
    with log as stderr:
        previous_fd = os.dup(2)
        try:
            os.dup2(stderr.fileno(), 2)
            with contextlib.redirect_stderr(stderr):
                try:
                    runpy.run_module(module, run_name="__main__", alter_sys=True)
                except Exception:  # noqa: BLE001 - retain interpreter traceback in stderr log
                    traceback.print_exc()
                    raise SystemExit(1) from None
                except SystemExit as exc:
                    if exc.code is not None and not isinstance(exc.code, int):
                        print(exc.code, file=sys.stderr)
                        raise SystemExit(1) from None
                    raise
        finally:
            stderr.flush()
            os.dup2(previous_fd, 2)
            os.close(previous_fd)


if __name__ == "__main__":
    main()
