"""Read-only PowerShell commands whose ``$( ... )`` substitutions the bash policies cannot read.

The built-in shell policies refuse every command substitution, because a bash one can run
anything. A PowerShell command made only of read-only commands, with read-only
substitutions, is judged with each substitution replaced by a plain word instead. Any other
shape is left alone, so it keeps the refusal.
"""

from __future__ import annotations

import re

PLACEHOLDER = "__read_only_substitution__"

# A cmdlet binds a substituted value as an argument, whatever its text.
_READ_ONLY_CMDLETS = frozenset(
    {"get-childitem", "gci", "ls", "dir", "get-content", "gc", "cat", "get-item", "gi"}
    | {"select-object", "sort-object", "measure-object", "test-path", "resolve-path"}
    | {"split-path", "join-path", "get-location", "pwd", "get-date", "write-output", "write-host"}
    | {"echo"}
)
# A native tool parses a substituted value as an option when it starts with ``-``, so a
# substitution may follow only a ``--``.
_READ_ONLY_NATIVE_TOOLS = frozenset({"git", "rg", "grep", "head", "tail", "wc"})
_GIT_READ_SUBCOMMANDS = frozenset(
    {"status", "log", "diff", "show", "rev-parse", "ls-files", "ls-tree", "describe"}
    | {"merge-base", "rev-list"}
)
# Short options (``-n``, ``-sb``, ``-3``) and these long ones only read; any other long
# option may write (``--output``) or run a program (``--ext-diff``).
_GIT_FLAG = re.compile(
    r"-[A-Za-z0-9]+|--(?:oneline|stat|numstat|shortstat|name-only|name-status|short|porcelain"
    r"|branch|no-color|show-toplevel|show-prefix|show-cdup|abbrev-ref|symbolic-full-name"
    r"|verify|cached|staged|all|graph|decorate|first-parent|no-merges|merges|reverse|follow"
    r"|others|ignored|exclude-standard|deleted|modified|full-name|tags|always|count"
    r"|(?:max-count|format|pretty|since|until|author|grep|abbrev|diff-filter)=.+)?"
)
# ripgrep runs the program of ``--pre`` on every file and the one of ``--hostname-bin``.
_RG_PROGRAM_OPTION = re.compile(r"--(?:pre|hostname-bin)", re.I)
# A path that leaves the working directory: ``..\x``, ``a/../b``, ``/x``, ``~``, ``C:\x``.
_ESCAPING_PATH = re.compile(r"(?:^|[\\/=])\.\.(?:[\\/]|$)|^[\\/~]|^[A-Za-z]:")
_PROGRAM = re.compile(r"[a-z][a-z0-9-]*")
_VARIABLE = re.compile(r"\$[A-Za-z_]\w*")
_NO_SUBSTITUTION = re.compile(r"(?!)")  # never matches: a substitution body holds none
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


def _arguments_are_read_only(program: str, arguments: list[str]) -> bool:
    if any(_ESCAPING_PATH.search(argument) for argument in arguments):
        return False
    if program == "rg":
        return not any(_RG_PROGRAM_OPTION.match(argument) for argument in arguments)
    if program != "git":
        return True
    if not arguments or arguments[0] not in _GIT_READ_SUBCOMMANDS:
        return False
    return all(
        not argument.startswith("-") or _GIT_FLAG.fullmatch(argument) for argument in arguments[1:]
    )


def _is_read_only_stage(words: list[str], substituted: re.Pattern[str]) -> bool:
    """Whether one command is read-only and uses *substituted* values only as data.

    :param substituted: Matches a substitution, or a variable assigned from one.
    """
    program = _unquoted(words[0]).lower().removesuffix(".exe")
    native = program in _READ_ONLY_NATIVE_TOOLS
    if not _PROGRAM.fullmatch(program) or not (native or program in _READ_ONLY_CMDLETS):
        return False
    arguments = [_unquoted(word) for word in words[1:]]
    if not _arguments_are_read_only(program, arguments):
        return False
    after_separator = False
    for argument in arguments:
        if substituted.search(argument) and (
            argument.startswith("-") or (native and not after_separator)
        ):
            return False
        after_separator |= argument == "--"
    return True


def _is_read_only_body(body: str) -> bool:
    tokens = _tokens(body) if _BODY.fullmatch(body) else None
    stages = None if tokens is None else _statements(tokens)
    # ``|`` is the only operator a body may hold, so every stage must be there and read-only.
    return (
        stages is not None
        and tokens is not None
        and len(stages) == tokens.count("|") + 1
        and all(_is_read_only_stage(stage, _NO_SUBSTITUTION) for stage in stages)
    )


def _assigned_variable(words: list[str]) -> str | None:
    """Return ``name`` of ``$name = <substitution>`` (spelled with or without spaces)."""
    if len(words) == 1:
        words = list(words[0].partition("="))
    if len(words) == 3 and words[1:] == ["=", PLACEHOLDER] and _VARIABLE.fullmatch(words[0]):
        return words[0][1:]
    return None


def mask_read_only_substitutions(command: str) -> str:
    """Replace each ``$( ... )`` of a read-only PowerShell command with a plain word.

    :param command: PowerShell command text.
    :returns: The command with every substitution replaced by :data:`PLACEHOLDER`, or
        *command* itself when it has none or any part is not provably read-only.
    """
    if "$(" not in command or "`" in command or PLACEHOLDER in command:
        return command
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
    if statements is None:
        return command
    variables = [name for words in statements if (name := _assigned_variable(words))]
    substituted = re.compile(
        "|".join([re.escape(PLACEHOLDER), *(rf"[$@]\{{?{name}\b" for name in variables)]), re.I
    )
    if not all(
        _assigned_variable(words) or _is_read_only_stage(words, substituted)
        for words in statements
    ):
        return command
    return masked
