"""Read-only PowerShell commands whose ``$( ... )`` substitutions the bash policies cannot read.

The built-in shell policies refuse every command substitution, because a bash one can run
anything. A PowerShell command made only of read-only commands, with read-only
substitutions, is judged with each substitution replaced by a plain word instead. Any other
shape is left alone, so it keeps the refusal.

A substitution body may only list repository-relative paths or revisions (``git ls-files``,
``Get-ChildItem``), so its text is a path, never a script block, option or network path.
"""

from __future__ import annotations

import re

from omnigent.policies.windows_shell import normalize_punctuation, separator_index

PLACEHOLDER = "__read_only_substitution__"

_LISTING_CMDLETS = frozenset({"get-childitem", "gci", "ls", "dir"})
# These take the substituted text as a path.
_PATH_CMDLETS = _LISTING_CMDLETS | {"get-content", "gc", "cat", "test-path"}
# These print the substituted text.
_TEXT_CMDLETS = frozenset({"write-output", "write-host", "echo"})
# Pipeline filters: their only arguments are these options and counts.
_FILTERS = {
    "select-object": re.compile(r"-(?:first|last|skip|unique)|\d+", re.I),
    "head": re.compile(r"-[nc]|\+?\d+"),
    "tail": re.compile(r"-[nc]|\+?\d+"),
    "wc": re.compile(r"-[lwc]"),
}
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
# A path that leaves the tree: ``..\x``, ``a/../b``, ``/x``, ``\\host\x``, ``~``, ``C:\x``.
_ESCAPING_PATH = re.compile(r"(?:^|[\\/=])\.\.(?:[\\/]|$)|^[\\/~]|^[A-Za-z]:")
# A PowerShell provider path: ``function:cd..``, ``env:PATH``, ``HKCU:\x``, ``Reg::x``.
_PROVIDER_PATH = re.compile(r"^[A-Za-z][\w.]*:|::")
_PROGRAM = re.compile(r"[a-z][a-z0-9-]*")
_VARIABLE = re.compile(r"\$[A-Za-z_]\w*")
# A substitution body: no nesting, redirection, separators, variables, escapes or splats.
_BODY = re.compile(r"[^$`(){};&<>#@\r\n]*")
_WORD = r"""(?:'[^']*'|"[^"]*"|[^\s'";|&<>(){}`])+"""
_TOKEN = re.compile(rf"(?P<operator>\r?\n|[;|&])|(?P<word>{_WORD})|\s+")


def _tokens(text: str) -> list[str] | None:
    """Split *text* into words and operators (``;`` ``|`` ``&`` newline), or ``None``.

    ``None`` when it holds anything else (redirection, grouping, braces, a stray quote).
    """
    tokens: list[str] = []
    index = 0
    while index < len(text):
        match = _TOKEN.match(text, index)
        if match is None:
            return None
        if match.lastgroup == "operator":
            tokens.append(match[0].strip() or ";")  # a line break ends a statement like ``;``
        elif match.lastgroup == "word":
            tokens.append(match[0])
        index = match.end()
    return tokens


def _statements(tokens: list[str]) -> list[list[str]]:
    statements: list[list[str]] = [[]]
    for token in tokens:
        if token in (";", "|", "&"):
            statements.append([])
        else:
            statements[-1].append(token)
    return [statement for statement in statements if statement]


def _unquoted(word: str) -> str:
    return word.replace("'", "").replace('"', "")


def _paths_stay_local(program: str, arguments: list[str]) -> bool:
    """Whether no argument, nor the value of ``-Path:x`` or ``--path=x``, leaves the tree.

    A comma makes an array of paths (``a,\\\\host\\share``), so each element is checked.
    """
    provider = program in _PATH_CMDLETS
    for argument in arguments:
        values = [argument]
        if argument.startswith("-"):
            values += [argument.partition(separator)[2] for separator in ":="]
        if any(
            _ESCAPING_PATH.search(element) or (provider and _PROVIDER_PATH.search(element))
            for value in values
            for element in value.split(",")
        ):
            return False
    return True


def _git_is_read_only(arguments: list[str], *, body: bool) -> bool:
    subcommands = _GIT_BODY_SUBCOMMANDS if body else _GIT_SUBCOMMANDS
    if not arguments or arguments[0] not in subcommands:
        return False
    if body and arguments[0] == "diff" and "--name-only" not in arguments:
        return False  # a diff body lists changed paths, not changed text
    return all(
        not argument.startswith("-") or _GIT_FLAG.fullmatch(argument) for argument in arguments[1:]
    )


def _is_body_stage(words: list[str], position: int) -> bool:
    """Whether a pipeline stage of a substitution lists paths or filters such a listing."""
    program = _unquoted(words[0]).lower().removesuffix(".exe")
    arguments = [_unquoted(word) for word in words[1:]]
    if position:
        return _is_filter(program, arguments)
    if program == "git":
        return _git_is_read_only(arguments, body=True) and _paths_stay_local(program, arguments)
    return program in _LISTING_CMDLETS and _paths_stay_local(program, arguments)


def _is_filter(program: str, arguments: list[str]) -> bool:
    pattern = _FILTERS.get(program)
    return pattern is not None and all(pattern.fullmatch(argument) for argument in arguments)


def _is_read_only_stage(words: list[str]) -> bool:
    """Whether one command of the outer text is read-only, with a substitution as data only."""
    program = _unquoted(words[0]).lower().removesuffix(".exe")
    arguments = [_unquoted(word) for word in words[1:]]
    if _is_filter(program, arguments):
        return True
    if not _PROGRAM.fullmatch(program):
        return False
    substituted = [PLACEHOLDER in argument for argument in arguments]
    if program in _PATH_CMDLETS | _TEXT_CMDLETS:
        # A cmdlet binds a substituted value as an argument, whatever its text.
        starts_option = any(
            s and a.startswith("-") for s, a in zip(substituted, arguments, strict=True)
        )
        return _paths_stay_local(program, arguments) and not starts_option
    if program not in ("git", "rg"):
        return False
    if program == "git" and not _git_is_read_only(arguments, body=False):
        return False
    if program == "rg" and not all(
        not argument.startswith("-") or _RG_FLAG.fullmatch(argument) for argument in arguments
    ):
        return False
    # A native tool parses a substituted value as an option when it starts with ``-``, so a
    # substitution may follow only a ``--``.
    separator = separator_index(arguments)
    return _paths_stay_local(program, arguments) and not any(substituted[:separator])


def _is_assignment_of_substitution(words: list[str]) -> bool:
    """Whether *words* are ``$name = <substitution>``, spelled with or without spaces."""
    if len(words) == 1:
        words = list(words[0].partition("="))
    return (
        len(words) == 3
        and _VARIABLE.fullmatch(words[0]) is not None
        and words[1:] == ["=", PLACEHOLDER]
    )


def _is_read_only_body(body: str) -> bool:
    tokens = _tokens(body) if _BODY.fullmatch(body) else None
    stages = None if tokens is None else _statements(tokens)
    # ``|`` is the only operator a body may hold, so every stage must be there and read-only.
    return (
        stages is not None
        and tokens is not None
        and len(stages) == tokens.count("|") + 1
        and all(_is_body_stage(stage, position) for position, stage in enumerate(stages))
    )


def mask_read_only_substitutions(command: str) -> str:
    """Replace each ``$( ... )`` of a read-only PowerShell command with a plain word.

    :param command: PowerShell command text.
    :returns: The command with every substitution replaced by :data:`PLACEHOLDER`, or
        *command* itself when it has none or any part is not provably read-only.
    """
    if "$(" not in command or "`" in command or PLACEHOLDER in command:
        return command
    if "@'" in command or '@"' in command:
        return command  # a here-string's quotes are text, which this scan would read as quotes
    if normalize_punctuation(command) != command:
        return command  # typographic quotes: PowerShell reads quotes this parser does not
    parts: list[str] = []
    quote = ""
    index = 0
    while index < len(command):
        char = command[index]
        if quote != "'" and command.startswith("$(", index):
            end = command.find(")", index + 2)
            if end < 0 or not _is_read_only_body(command[index + 2 : end]):
                return command
            parts.append(PLACEHOLDER)
            index = end + 1
            continue
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        parts.append(char)
        index += 1
    masked = "".join(parts)
    tokens = _tokens(masked)
    statements = None if tokens is None else _statements(tokens)
    if statements is None or not all(
        _is_assignment_of_substitution(words) or _is_read_only_stage(words) for words in statements
    ):
        return command
    return masked
