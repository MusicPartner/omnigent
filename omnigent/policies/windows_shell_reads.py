"""Read-only PowerShell commands whose ``$( ... )`` substitutions the bash policies cannot read.

The built-in shell policies refuse every command substitution, because a bash one can run
anything. A PowerShell command made only of read-only commands, with read-only
substitutions, is judged with each substitution replaced by a plain word instead. Any other
shape is left alone, so it keeps the refusal.

A substitution body may only list paths or revisions (``git ls-files``, ``Get-ChildItem``),
so its value is data, never a script block. The command is read with the analyzer's own
PowerShell splitter, so both agree on where every quote and substitution ends. Which
directories may be read is not decided here.
"""

from __future__ import annotations

import re
from itertools import pairwise

from omnigent.policies.windows_shell import (
    _POWERSHELL_ESCAPE,
    _SUBEXPRESSION,
    _ComputedArgument,
    _Splat,
    _split_with_pipes,
    _Statement,
    _VariableArgument,
    normalize_punctuation,
    separator_index,
)

PLACEHOLDER = "__read_only_substitution__"

_LISTING_CMDLETS = frozenset({"get-childitem", "gci", "ls", "dir"})
# These take the substituted text as a path.
_PATH_CMDLETS = _LISTING_CMDLETS | {"get-content", "gc", "cat", "test-path"}
# These print the substituted text.
_TEXT_CMDLETS = frozenset({"write-output", "write-host", "echo"})
# The pipeline filter: its only arguments are these options and counts.
_FILTERS = {"select-object": re.compile(r"-(?:first|last|skip|unique)|\d+", re.I)}
_GIT_SUBCOMMANDS = frozenset(
    {"status", "log", "diff", "show", "rev-parse", "ls-files", "ls-tree", "describe"}
    | {"merge-base", "rev-list"}
)
# What a body may list: paths and revisions, not file or message text.
_GIT_BODY_SUBCOMMANDS = frozenset(
    {"ls-files", "ls-tree", "rev-parse", "rev-list", "merge-base", "describe", "diff"}
)
# Only these options: any other may write (``--output``) or run a program (``--ext-diff``).
_GIT_FLAG = re.compile(
    r"-(?:\d+|[nsbqzcdmok]|sb)|--(?:oneline|stat|numstat|shortstat|name-only|name-status|short"
    r"|porcelain|branch|no-color|show-toplevel|show-prefix|show-cdup|abbrev-ref|verify|cached"
    r"|symbolic-full-name|staged|all|graph|decorate|first-parent|no-merges|merges|reverse"
    r"|others|exclude-standard|deleted|modified|full-name|tags|always|count"
    r"|(?:max-count|format|pretty|since|until|author|grep|abbrev|diff-filter)=.+)?"
)
# Any short option but ``-z`` (it runs a decompressor); no ``--pre`` or ``--hostname-bin``.
_RG_FLAG = re.compile(
    r"-(?!-)[A-Za-y0-9]+|--(?:files|files-with-matches|files-without-match|hidden|ignore-case"
    r"|smart-case|case-sensitive|fixed-strings|word-regexp|line-number|no-line-number|heading"
    r"|no-heading|count|column|no-ignore|json|stats"
    r"|(?:max-count|max-depth|context|after-context|before-context)=\d+|(?:glob|type|type-not)=.+)?"
)
_PROGRAM = re.compile(r"[a-z][a-z0-9-]*")
_VARIABLE = re.compile(r"\$[A-Za-z_]\w*")
# Text the splitter reads as words but PowerShell does not: redirection, script blocks,
# hashtables, braced names, escapes and here-strings.
_UNREAD_SYNTAX = re.compile(r"[<>{}`]|@[\"']")
_UNKNOWN_VALUES = (_ComputedArgument, _VariableArgument, _Splat)


def _git_is_read_only(arguments: list[str], *, body: bool) -> bool:
    subcommands = _GIT_BODY_SUBCOMMANDS if body else _GIT_SUBCOMMANDS
    if not arguments or arguments[0] not in subcommands:
        return False
    if body and arguments[0] == "diff" and "--name-only" not in arguments:
        return False  # a diff body lists changed paths, not changed text
    return all(
        not argument.startswith("-") or _GIT_FLAG.fullmatch(argument) for argument in arguments[1:]
    )


def _program(words: list[str]) -> str:
    return words[0].lower().removesuffix(".exe")


def _is_filter(program: str, arguments: list[str]) -> bool:
    pattern = _FILTERS.get(program)
    return pattern is not None and all(pattern.fullmatch(argument) for argument in arguments)


def _is_body_stage(statement: _Statement) -> bool:
    """Whether a statement of a substitution lists paths or filters such a listing."""
    words = statement.tokens
    if statement.called or any(isinstance(word, _UNKNOWN_VALUES) for word in words):
        return False
    program, arguments = _program(words), words[1:]
    if statement.piped:
        return _is_filter(program, arguments)
    if program == "git":
        return _git_is_read_only(arguments, body=True)
    return program in _LISTING_CMDLETS


def _is_read_only_stage(statement: _Statement) -> bool:
    """Whether one statement of the outer text is read-only, with a substitution as data only."""
    words = statement.tokens
    if statement.called or isinstance(words[0], _UNKNOWN_VALUES):
        return False
    program, arguments = _program(words), words[1:]
    if any(isinstance(argument, _Splat) for argument in arguments):
        return False
    if _is_filter(program, arguments):
        return True
    if not _PROGRAM.fullmatch(program):
        return False
    if program in _PATH_CMDLETS | _TEXT_CMDLETS:
        # A cmdlet binds a substituted value as an argument, whatever its text.
        return not any(
            isinstance(argument, _ComputedArgument) and argument.startswith("-")
            for argument in arguments
        )
    if program == "git" and not _git_is_read_only(arguments, body=False):
        return False
    if program == "rg" and not all(
        not argument.startswith("-") or _RG_FLAG.fullmatch(argument) for argument in arguments
    ):
        return False
    # A native tool parses a value as an option when it starts with ``-``, so a substitution
    # or variable may follow only a ``--``.
    separator = separator_index(arguments)
    return program in ("git", "rg") and not any(
        isinstance(argument, _UNKNOWN_VALUES) for argument in arguments[:separator]
    )


def _is_assignment_of_substitution(words: list[str]) -> bool:
    """Whether *words* are ``$name = $( ... )``, spelled with or without spaces."""
    if len(words) == 1:
        words = list(words[0].partition("="))
    return (
        len(words) == 3
        and _VARIABLE.fullmatch(words[0]) is not None
        and words[1:] == ["=", _SUBEXPRESSION]
    )


def _is_read_only_string_body(body: str) -> bool:
    """Whether the ``$( )`` body of a double-quoted string only lists paths."""
    nested: list[str] = []
    hazards: list[str] = []
    statements = _split_with_pipes(
        body, escape=_POWERSHELL_ESCAPE, embedded=nested, powershell=True, hazards=hazards
    )
    return (
        bool(statements)
        and not (nested or hazards)
        and all(statement.level == 0 and _is_body_stage(statement) for statement in statements)
    )


def _is_read_only(statements: list[_Statement], bodies: list[str]) -> bool:
    for statement in statements:
        if statement.level == 0:
            if not (
                _is_assignment_of_substitution(statement.tokens) or _is_read_only_stage(statement)
            ):
                return False
        elif statement.level > 1 or not _is_body_stage(statement):
            return False  # a nested substitution, or one that does more than list paths
    return all(_is_read_only_string_body(body) for body in bodies)


def mask_read_only_substitutions(command: str) -> str:
    """Replace each ``$( ... )`` of a read-only PowerShell command with a plain word.

    :param command: PowerShell command text.
    :returns: The command with every substitution replaced by :data:`PLACEHOLDER`, or
        *command* itself when it has none or any part is not provably read-only.
    """
    if "$(" not in command or PLACEHOLDER in command or _UNREAD_SYNTAX.search(command):
        return command
    if normalize_punctuation(command) != command:
        return command  # typographic quotes and dashes: left to the analyzer
    bodies: list[str] = []
    hazards: list[str] = []
    spans: list[tuple[int, int]] = []
    statements = _split_with_pipes(
        command,
        escape=_POWERSHELL_ESCAPE,
        embedded=bodies,
        powershell=True,
        hazards=hazards,
        spans=spans,
    )
    spans.sort()
    closed = all(end < len(command) and command[end] == ")" for _, end in spans)
    apart = all(left[1] < right[0] for left, right in pairwise(spans))
    if hazards or not (spans and closed and apart) or not _is_read_only(statements, bodies):
        return command
    parts: list[str] = []
    position = 0
    for start, end in spans:
        parts += [command[position:start], PLACEHOLDER]
        position = end + 1
    return "".join([*parts, command[position:]])
