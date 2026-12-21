"""Fork-owned classifier that maps PowerShell, cmd and Windows wrapper commands to POSIX.

The built-in shell policies parse bash only. This module turns a Windows-shaped
command into POSIX-equivalent command strings the existing policy logic already
classifies (``Remove-Item -Recurse C:\\x`` becomes ``rm -rf /x``), and reports what
it cannot analyse. Deletes run through ``find -delete`` / ``find -exec rm`` or an
interpreter one-liner (``python -c "shutil.rmtree(p)"``) become ``rm -rf`` too, in
any shell. It is platform-neutral: policies run on the server, which may
be Linux, so nothing here keys on the host OS.
"""

from __future__ import annotations

import base64
import binascii
import re
import shlex
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field

# Tools that run a shell command; a superset of the upstream SHELL_TOOLS on Windows.
WINDOWS_SHELL_TOOLS: frozenset[str] = frozenset(
    {"PowerShell", "powershell", "pwsh", "shell", "shell_command", "exec_command", "local_shell"}
)

_MAX_NESTING = 4
_POWERSHELL_ESCAPE = "`"
_CMD_ESCAPE = "^"
_UNQUOTED_BREAKS = ";|&\n(){}"
# Stands in for a PowerShell subexpression argument; like a ``$variable``, its value is unknown.
_SUBEXPRESSION = "$(...)"

_REMOVE_VERBS = frozenset({"remove-item", "ri", "rm", "del", "erase", "rd", "rmdir"})
_CMD_REMOVE_VERBS = frozenset({"del", "erase", "rd", "rmdir"})
_CD_VERBS = frozenset({"cd", "chdir", "sl", "set-location", "push-location", "pushd"})
_PUSH_VERBS = frozenset({"push-location", "pushd"})
_POP_VERBS = frozenset({"pop-location", "popd"})
_DISK_VERBS = frozenset(
    {"format-volume", "clear-disk", "remove-partition", "initialize-disk", "diskpart"}
)
_OPAQUE_VERBS = frozenset(
    {"iex", "invoke-expression", "start-process", "start", "saps", "invoke-command", "icm"}
)
_SHELL_INTERPRETERS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
# Commands that run another command; the policies judge the inner one.
_PREFIX_COMMANDS = frozenset(
    {"env", "sudo", "doas", "nohup", "nice", "time", "command", "exec", "stdbuf", "timeout"}
)
_PREFIX_VALUE_OPTIONS = {
    "env": ("-u", "--unset", "-C", "--chdir"),
    "sudo": ("-u", "--user", "-g", "--group", "-C", "-D", "--chdir", "-h", "--host"),
    "doas": ("-u", "-C"),
    "nice": ("-n", "--adjustment"),
    "timeout": ("-s", "--signal", "-k", "--kill-after"),
}
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_POWERSHELL_HOSTS = frozenset({"powershell", "pwsh"})
_EXECUTABLE_SUFFIXES = (".exe", ".cmd", ".bat", ".com")
_GIT_PATH_OPTIONS = frozenset({"-C", "--git-dir", "--work-tree"})

# Parameters of Remove-Item / Set-Location that take a value.
_POWERSHELL_VALUE_PARAMETERS = frozenset(
    {
        "-path",
        "-literalpath",
        "-include",
        "-exclude",
        "-filter",
        "-credential",
        "-stream",
        "-erroraction",
        "-ea",
    }
)
_POWERSHELL_PATH_PARAMETERS = frozenset({"-path", "-literalpath"})
# Listings whose output a piped Remove-Item deletes; their paths become its targets.
_ENUMERATOR_VERBS = frozenset({"get-childitem", "gci", "ls", "dir", "get-item", "gi"})
_ENUMERATOR_VALUE_PARAMETERS = _POWERSHELL_VALUE_PARAMETERS | {"-depth", "-attributes"}
_POWERSHELL_HOST_VALUE_FLAGS = (
    "executionpolicy",
    "windowstyle",
    "version",
    "outputformat",
    "inputformat",
    "configurationname",
    "custompipename",
    "settingsfile",
)

_TEXT_HAZARDS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"\[\s*(?:system\.)?environment\s*\]\s*::\s*currentdirectory", re.I),
        "[Environment]::CurrentDirectory changes the working directory",
    ),
    (
        re.compile(r"setcurrentdirectory", re.I),
        "SetCurrentDirectory changes the working directory",
    ),
    (re.compile(r"-workingdirectory\b", re.I), "-WorkingDirectory changes the working directory"),
    (
        re.compile(r"(?<!\w)function:\w", re.I),
        "the function: drive hands out script blocks (such as cd) that cannot be checked",
    ),
    (
        re.compile(r"\[\s*(?:system\.)?io\.(?:directory|file)\s*\]\s*::\s*delete", re.I),
        "a direct .NET delete cannot be analysed",
    ),
    (
        # PowerShell method calls on a variable or a ``(...)`` expression that delete, move,
        # stop or run something.
        re.compile(
            r"(?:\$[\w:]+|\))(?:\.\w+)*\.(?:delete\w*|moveto|kill|start|invoke\w*"
            r"|setaccesscontrol|encrypt|decrypt)\s*\(",
            re.I,
        ),
        "{match}() cannot be checked",
    ),
)
_RISKY_METHOD = re.compile(
    r"^(?:delete\w*|moveto|kill|start|invoke\w*|setaccesscontrol|encrypt|decrypt)$", re.I
)
_FOREACH_VERBS = frozenset({"%", "foreach-object", "foreach"})
# Commands whose arguments the policies read; a splatted or computed argument hides them.
# Native tools whose options a variable's text could set (``git log $f`` with ``--output=x``).
_VARIABLE_GATED = frozenset({"git", "gh", "glab", "rg"})
_ARGUMENT_GATED = _VARIABLE_GATED | _REMOVE_VERBS
# PowerShell reads these as quotes: ‘ ’ ‚ ‛ as ``'`` and “ ” „ as ``"``, and the en dash,
# em dash and horizontal bar (U+2013..U+2015) as the ``-`` that starts a parameter.
_TYPOGRAPHIC_PUNCTUATION = str.maketrans(
    "\u2018\u2019\u201a\u201b\u201c\u201d\u201e\u2013\u2014\u2015", "''''\"\"\"---"
)
# A cmd ``for`` loop variable, e.g. ``%d`` or ``%%d`` in a batch file.
_CMD_LOOP_VARIABLE = re.compile(r"^%%?[A-Za-z]$")
# cmd accepts switches glued to a built-in's name: ``rd/s/q``, ``del/f``.
_CMD_GLUED_SWITCHES = re.compile(r"^(?P<verb>rd|rmdir|del|erase|cd|chdir)(?P<switches>/.+)$", re.I)
# ``robocopy SRC DST /MIR`` deletes what DST holds beyond SRC; ``/MOVE`` deletes SRC.
_ROBOCOPY_PURGE = frozenset({"/mir", "/purge"})
_ROBOCOPY_MOVE = frozenset({"/move", "/mov"})
# PowerShell assignment operators: ``=``, ``+=``, ``??=`` and friends.
_POWERSHELL_ASSIGNMENT = re.compile(r"^(?:[-+*/%]|\?\?)?=")
# A literal value that a later statement may use as its command: no expansion or substitution.
_LITERAL_VALUE = re.compile(r"^[^$`]*$")
_VARIABLE_REFERENCE = r"\$(?:\{(?P<braced>[\w:]+)\}|(?P<plain>[\w:]+))"
_VARIABLE_HEAD = re.compile(_VARIABLE_REFERENCE)
_SPLAT = re.compile(r"@[A-Za-z_]\w*")
_PS_QUOTED_LITERAL = r"""(?:'(?:[^'$`]|'')*'|"(?:[^"$`]|"")*")"""
_PS_LITERAL_LIST = rf"{_PS_QUOTED_LITERAL}(?:[ \t]*,\s*{_PS_QUOTED_LITERAL})*"
# Inside ``@( )`` a line break separates elements like a comma does.
_PS_LITERAL_ARRAY = rf"{_PS_QUOTED_LITERAL}(?:[ \t]*(?:,|\r?\n)\s*{_PS_QUOTED_LITERAL})*"
# The opening line of a here-string: ``@"`` or ``@'`` ends its line. It closes at a line that
# starts with the same quote and ``@``; quotes inside it are text, and only ``@"`` expands.
# It is read as one only where a word starts; anywhere else (``-InputObject:@"``,
# ``[string]@"``, ``'a'+@"``) whether PowerShell does depends on the parsing mode, so it asks.
_HERE_STRING_START = re.compile(r"@([\"'])[ \t]*\r?\n")
_HERE_STRING_IN_WORD = re.compile(r"(?<![\s;|&(){}])@[\"'][ \t]*\r?\n")
_HERE_STRING_IN_WORD_REASON = "a here-string that does not start a word cannot be read"
_HIDDEN_BODY_REASON = "a comment or here-string inside a quoted $( ) cannot be read"
# ``${...}`` names any variable, quotes and spaces included: ``${a'}`` is not a quote.
_ODD_BRACED_VARIABLE = re.compile(r"\$\{(?![\w:]+\})")
# A git revision suffix such as the ``{u}`` of ``@{u}..HEAD`` or ``{1}`` of ``HEAD@{1}``.
_GIT_REVISION_SUFFIX = re.compile(r"\{(?:u|upstream|push|-?\d+)\}")
_PS_LITERAL_ASSIGNMENT = re.compile(
    rf"[ \t]*=[ \t]*(?P<value>@\(\s*{_PS_LITERAL_ARRAY}\s*\)|{_PS_LITERAL_LIST})"
    r"(?=[ \t]*(?:[;\r\n}]|$)|[ \t]+#)"
)
_PS_LITERAL_ELEMENT = re.compile(_PS_QUOTED_LITERAL)
_PS_LITERAL_SCAN = re.compile(
    r"""(?P<comment>(?<![^\s;|&(){}])(?:<\#[\s\S]*?(?:\#>|\Z)|\#[^\n]*))"""
    r"""|(?P<quoted>(?<![^\s;|&(){}])@(?P<here>["'])[ \t]*\r?\n[\s\S]*?(?:\n(?P=here)@|\Z)"""
    rf"""|'(?:[^']|'')*'|"(?:[^"`]|`[\s\S]|"")*")"""
    rf"|{_VARIABLE_REFERENCE}|{_SPLAT.pattern}|`(?:\r?\n|[\s\S])|[;\n(){{}}\[\]]"
)
_PS_OTHER_WRITE = re.compile(
    rf"(?:[ \t]*,[ \t]*{_VARIABLE_REFERENCE})*[ \t]*"
    r"(?:\bin\b|\+\+|--|(?:[-+*/%]|\?\?)?=(?!=)|\[|\.(?!\.))",
    re.I,
)
_PS_INDIRECT_WRITE = re.compile(
    r"(?<![\w-])(?:set-variable|new-variable|clear-variable|remove-variable|"
    r"sv|set|nv|clv|rv|(?:set|clear|new|remove)-item\s+['\"]?variable:)\b"
    r"|(?<!\w)-(?:ov|outv\w*|pv|pipelinev\w*|ev|errorv\w*|wv|warningv\w*|iv|informationv\w*)\b",
    re.I,
)
_PowerShellLiterals = dict[str, str | tuple[str, ...]]
_ENVIRONMENT_REFERENCE = re.compile(
    r"%(?P<percent>[^%\s]+)%|\$\{?env:(?P<powershell>[A-Za-z_][A-Za-z0-9_()]*)\}?",
    re.I,
)
# Environment variables that name a critical location, mapped to a spelling
# :func:`to_posix_path` understands.
_ENVIRONMENT_PATHS: dict[str, str] = {
    "userprofile": "~",
    "home": "~",
    "homepath": "~",
    "systemroot": "C:\\Windows",
    "windir": "C:\\Windows",
    "programfiles": "C:\\Program Files",
    "programfiles(x86)": "C:\\Program Files (x86)",
    "programw6432": "C:\\Program Files",
    "programdata": "C:\\ProgramData",
    "systemdrive": "C:",
    "homedrive": "C:",
}
_DRIVE_PATH = re.compile(r"^(?P<drive>[A-Za-z]):(?P<rest>[/\\].*)?$")
# Git-bash / WSL / Cygwin spellings of a drive: ``/c``, ``/mnt/c/x``, ``/cygdrive/c``.
_POSIX_DRIVE_PATH = re.compile(r"^/(?:(?:mnt|cygdrive)/)?(?P<drive>[A-Za-z])(?P<rest>/.*)?$")
_CMD_FLAGS = re.compile(r"^(?:/[sqfpa](?::\w+)?)+$", re.I)
_CMD_RUN_FLAG = re.compile(r"^/[ckr]", re.I)
_CD_GLUED = re.compile(r"^(?P<verb>cd|chdir)(?=\.\.|[\\/])", re.I)
_SHELL_C_FLAG = re.compile(r"^-[A-Za-z]*c[A-Za-z]*$")
_DRIVE_ARGUMENT = re.compile(r"^[A-Za-z]:")
_DRIVE_SWITCH = re.compile(r"^[A-Za-z]:$")

# ``find`` actions that run a command per match, and the commands that delete what they get.
_FIND_EXEC_ACTIONS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
_FIND_LEADING_OPTIONS = re.compile(r"^-(?:[HLP]+|D|O\d*)$")
_DELETE_COMMANDS = _REMOVE_VERBS | {"unlink", "shred"}
# Interpreters that run a code string, and the flag that passes it, e.g. ``python -c '...'``.
_CODE_FLAGS: tuple[tuple[re.Pattern[str], re.Pattern[str]], ...] = (
    (re.compile(r"^(?:python[\d.]*w?|py|pypy\d*)$"), re.compile(r"^-[A-Za-z]*c$")),
    (re.compile(r"^(?:node|nodejs)$"), re.compile(r"^(?:-p?e|-p|--eval|--print)$")),
    (re.compile(r"^(?:perl|ruby)$"), re.compile(r"^-[A-Za-z]*[eE]$")),
)
_NODE_INLINE_CODE = re.compile(r"^--(?:eval|print)=(?P<code>.*)$", re.S)
# File and directory delete APIs of those interpreters and .NET.
_DELETE_API = re.compile(
    r"rmtree|remove_tree|removedirs|\brm_r|\bfs(?:\.promises)?\.(?:rm|rmdir|unlink)\b"
    r"|rmsync|rmdirsync|unlinksync|\bunlink\b|\brmdir\b|\bos\.remove\b"
    r"|fileutils\.(?:rm|remove)\w*|\b(?:file|directory)\s*\]?\s*(?:::|\.)\s*delete\b"
    r"|remove-item|\brm\s+-\w*r",
    re.I,
)


# Syntax only PowerShell gives a meaning: the call operator at a statement start, a
# backtick escape, a pipe into ForEach-Object / Where-Object, a ``$x =`` assignment and
# dot-sourcing a quoted name.
_POWERSHELL_SYNTAX = re.compile(
    r"(?:^|[;|{(\n])\s*&\s*\S"
    r"|`"
    r"|\|\s*(?:%|\?|foreach-object|where-object)(?=[\s{]|$)"
    r"|(?:^|[;{\n])\s*\$[\w:]+\s*(?:[-+*/%]|\?\?)?=(?!=)"
    r"|(?:^|[;{\n])\s*\.\s*[\"']"
    r"|@[\"'][ \t]*\r?\n",
    re.I,
)


def uses_powershell_syntax(command: str | Sequence[str]) -> bool:
    """Whether *command* uses syntax that only PowerShell reads, e.g. ``& "git" push``."""
    parts = [command] if isinstance(command, str) else command
    return any(_POWERSHELL_SYNTAX.search(part) for part in parts)


@dataclass
class ShellAnalysis:
    """What the classifier found in one command.

    :param commands: POSIX-equivalent statements, e.g. ``["rm -rf /x"]``.
    :param unanalysable: Reasons the command hides behaviour that cannot be inspected.
    :param disk_destruction: Statements that format, wipe or repartition a disk.
    :param skip_path_heads: See :func:`analyze_command`.
    """

    commands: list[str] = field(default_factory=list)
    unanalysable: list[str] = field(default_factory=list)
    disk_destruction: list[str] = field(default_factory=list)
    skip_path_heads: bool = False
    strip_prefixes: bool = False
    keep_drive: bool = False
    # Variables the command itself set to a literal, e.g. ``R="D:/repo"`` then ``"$R/x.exe"``.
    literals: dict[str, str] = field(default_factory=dict)


def analyze_command(
    command: str | Sequence[str],
    *,
    powershell: bool = False,
    skip_path_heads: bool = False,
    strip_prefixes: bool = False,
    keep_drive: bool = False,
) -> ShellAnalysis:
    """Normalise a PowerShell / cmd / wrapper command (string or argv) to POSIX statements.

    Statements the POSIX parser already reads the same way are left out unless the
    shell is PowerShell, whose quoting and separators differ from POSIX.

    :param command: The command text, or an argv list such as
        ``["pwsh", "-Command", "Remove-Item -Recurse x"]``.
    :param powershell: ``True`` when the tool is a PowerShell-family shell: every
        statement is emitted, not only the ones that needed translation.
    :param strip_prefixes: Also judge the command behind ``env``, ``sudo``, ``nohup`` and
        similar wrappers, for policies whose own parser does not unwrap them.
    :param skip_path_heads: Leave statements whose executable is a drive path
        to the upstream policy, which asks about them itself.
    :param keep_drive: Spell directory-change targets as ``/<drive>/...`` (see
        :func:`to_posix_path`) so a policy can tell drives apart.
    :returns: The derived POSIX statements plus anything unanalysable.
    """
    analysis = ShellAnalysis(
        skip_path_heads=skip_path_heads,
        strip_prefixes=strip_prefixes,
        keep_drive=keep_drive,
    )
    if isinstance(command, str):
        _analyze_text(command, _POWERSHELL_ESCAPE, analysis, 0, powershell)
    elif len(command) == 1:
        _analyze_text(str(command[0]), _POWERSHELL_ESCAPE, analysis, 0, powershell)
    elif command:
        _map_statement([str(part) for part in command], analysis, 0, powershell)
    return analysis


def to_posix_path(path: str, *, keep_drive: bool = False) -> str:
    """Map a Windows path to a form the POSIX path rules already judge correctly.

    Drive roots and the Windows / Program Files trees map to ``/`` and ``/usr/...``
    (catastrophic), ``C:\\Users`` to ``/home``, home-directory variables to ``~``,
    and any other drive path to the same path without its drive.

    :param path: A path token, e.g. ``C:\\work\\x`` or ``$env:USERPROFILE``.
    :param keep_drive: Map a drive path to ``/<drive>/<rest>`` with no special trees
        (lower-cased for ``C:`` spellings, as Windows paths are case-insensitive).
    :returns: The POSIX spelling, e.g. ``/work/x`` or ``~``.
    """
    text = _ENVIRONMENT_REFERENCE.sub(_expand_environment, path.strip())
    if text.startswith("\\\\?\\"):
        text = text[4:]
    text = text.replace("\\", "/") if "\\" in text else text
    drive_match = _DRIVE_PATH.match(text) or _POSIX_DRIVE_PATH.match(text)
    if drive_match is None:
        return text
    if keep_drive:
        drive = drive_match.group("drive").lower()
        folded = _DRIVE_PATH.match(text) is not None
        rest = drive_match.group("rest") or ""
        return f"/{drive}" + (rest.lower() if folded else rest).rstrip("/")
    rest = (drive_match.group("rest") or "").rstrip("/")
    segments = [segment for segment in rest.split("/") if segment]
    if not segments:
        return "/"
    first = segments[0].lower()
    if first == "windows" or first.startswith(("program files", "programdata")):
        return "/usr/" + "/".join(segments)
    if first == "users":
        return "/".join(["/home", *segments[1:]])
    return "/" + "/".join(segments)


def _expand_environment(match: re.Match[str]) -> str:
    name = (match.group("percent") or match.group("powershell")).lower()
    return _ENVIRONMENT_PATHS.get(name, match.group(0))


def normalize_punctuation(text: str) -> str:
    """Spell the typographic quotes and dashes PowerShell reads as ASCII ones."""
    return text.translate(_TYPOGRAPHIC_PUNCTUATION)


def split_statements(text: str, *, escape: str) -> list[list[str]]:
    """Split a PowerShell / cmd command line into statements of unquoted tokens.

    A backslash is literal; *escape* (backtick for PowerShell, caret for cmd) is the
    escape character. ``;`` ``&`` ``&&`` ``||`` ``|``, newlines and grouping
    brackets all end a statement; a PowerShell subexpression argument does not (see
    :func:`_split_with_pipes`).

    :param text: The command line.
    :param escape: The dialect's escape character.
    :returns: One token list per non-empty statement.
    """
    if escape == _POWERSHELL_ESCAPE:
        text = normalize_punctuation(text)
    return [statement.tokens for statement in _split_with_pipes(text, escape=escape)]


@dataclass
class _Statement:
    """One statement from :func:`_split_with_pipes`.

    :param piped: It reads a single ``|``'s output.
    :param called: It follows a single ``&`` (PowerShell's call operator).
    :param level: How many argument subexpressions enclose it; a pipe feeds it the
        previous statement of the same level.
    """

    tokens: list[str]
    piped: bool
    called: bool
    level: int


@dataclass
class _Suspended:
    """A statement paused while the subexpression in its argument is split."""

    tokens: list[str]
    word: list[str]
    receives_pipe: bool
    called: bool
    start: int


class _Splat(str):
    """An unquoted PowerShell ``@name`` argument."""


class _ComputedArgument(str):
    """A PowerShell argument containing a subexpression or hashtable syntax."""


class _VariableArgument(str):
    """A PowerShell argument that expands a variable, e.g. ``$f``, ``$local:f`` or ``"a$f"``."""


def _split_with_pipes(
    text: str,
    *,
    escape: str,
    embedded: list[str] | None = None,
    powershell: bool = False,
    hazards: list[str] | None = None,
    spans: list[tuple[int, int]] | None = None,
) -> list[_Statement]:
    """Like :func:`split_statements`, flagging statements that read a single ``|``'s output
    and statements that follow a single ``&`` (PowerShell's call operator).

    In PowerShell, a ``( ... )``, ``$( ... )`` or ``@( ... )`` argument stays in its
    statement as ``$(...)``, an unknown value like a ``$variable``; the
    statements inside it are returned separately, one level deeper. So does the
    command after ``& (``: ``& (gcm git) push`` runs a computed command.

    :param embedded: Receives the text of each ``$( ... )`` inside a double-quoted
        string, which PowerShell and POSIX shells run.
    :param hazards: Receives a reason for syntax this splitter cannot read the way
        PowerShell does.
    :param spans: Receives the ``(start, end)`` text indexes of each outermost argument
        subexpression and each ``$( ... )`` in a double-quoted string, ``end`` being the
        index of its ``)`` (or the text's length when it is unclosed).
    """
    statements: list[_Statement] = []
    receives_pipe = False
    called = False
    tokens: list[str] = []
    word: list[str] = []
    in_word = quoted_word = computed_word = variable_word = False
    in_braced_variable = False
    quote: str | None = None
    single_quotes = escape == _POWERSHELL_ESCAPE
    # One entry per open ``(``: the paused statement, or ``None`` for a grouping bracket.
    open_brackets: list[_Suspended | None] = []

    def flush_word() -> None:
        nonlocal in_word, quoted_word, computed_word, variable_word
        if in_word:
            token = "".join(word)
            if powershell and computed_word:
                token = _ComputedArgument(token)
            elif powershell and not quoted_word and _SPLAT.fullmatch(token):
                token = _Splat(token)
            elif powershell and variable_word:
                token = _VariableArgument(token)
            tokens.append(token)
            word.clear()
            in_word = quoted_word = computed_word = variable_word = False

    def flush_statement() -> None:
        nonlocal receives_pipe, called
        flush_word()
        if tokens:
            level = sum(bracket is not None for bracket in open_brackets)
            statements.append(_Statement(list(tokens), receives_pipe, called, level))
            tokens.clear()
            receives_pipe = False
            called = False

    def note_body(inner: str) -> None:
        """Record the ``$( )`` body of a string, which PowerShell runs."""
        if embedded is not None:
            embedded.append(inner)
        if hazards is not None and _hidden_in_body(inner) and _HIDDEN_BODY_REASON not in hazards:
            hazards.append(_HIDDEN_BODY_REASON)

    def close_bracket() -> None:
        """Close the innermost ``(``, resuming its paused statement if it has one."""
        nonlocal tokens, word, in_word, computed_word, receives_pipe, called
        flush_statement()
        suspended = open_brackets.pop()
        if suspended is None:
            return
        if spans is not None and not any(open_brackets):
            spans.append((suspended.start, index))
        tokens, word = suspended.tokens, suspended.word
        receives_pipe, called = suspended.receives_pipe, suspended.called
        word.append(_SUBEXPRESSION)
        in_word = computed_word = True

    index = 0
    while index < len(text):
        char = text[index]
        following = text[index + 1] if index + 1 < len(text) else ""
        if quote is not None:
            if char == quote:
                quote = None
            elif quote == '"' and single_quotes and char == "$" and following == "(":
                end = _closing_bracket(text, index + 1)
                note_body(text[index + 2 : end])
                if spans is not None:
                    spans.append((index, end))
                word.append(text[index : end + 1])
                computed_word = True
                index = end
            elif quote == '"' and single_quotes and char == "$" and following == "{":
                end = _braced_variable_end(text, index + 1)
                word.append(text[index : end + 1])  # ``"${a"}"``: the quote names the variable
                variable_word = True
                index = end
            elif char == escape and quote == '"' and following:
                word.append(following)
                index += 1
            else:
                word.append(char)
                variable_word |= quote == '"' and char == "$"
        elif char == "$" and following == "{" and single_quotes:
            end = _braced_variable_end(text, index + 1)
            word.append(text[index : end + 1])  # ``${a'}``: quotes in the braces are its name
            in_word = variable_word = True
            index = end
        elif (
            char == "@"
            and single_quotes
            and (here_string := _HERE_STRING_START.match(text, index))
        ):
            if in_word:
                # ``-InputObject:@"``, ``[string]@"``: whether PowerShell starts a here-string
                # here depends on its parsing mode, which this splitter does not follow.
                if hazards is not None and _HERE_STRING_IN_WORD_REASON not in hazards:
                    hazards.append(_HERE_STRING_IN_WORD_REASON)
                word.append(char)
            else:
                # A here-string: its quotes are text, and ``@"`` still runs ``$( )`` in it.
                terminator = "\n" + here_string[1] + "@"
                end = text.find(terminator, here_string.end() - 1)
                body = text[here_string.end() : len(text) if end < 0 else end]
                if here_string[1] == '"':
                    bodies: list[str] = []
                    expands, runs = _expand_here_string(body, bodies)
                    for inner in bodies:
                        note_body(inner)
                    variable_word |= expands
                    computed_word |= runs
                word.append(body)
                in_word = quoted_word = True
                index = (len(text) if end < 0 else end + len(terminator)) - 1
        elif char == '"' or (char == "'" and single_quotes):
            quote = char
            in_word = quoted_word = True
        elif char == escape and following:
            if following != "\n":
                word.append(following)
                in_word = quoted_word = True
            index += 1
        elif char == "<" and following == "#" and not in_word and single_quotes:
            end = text.find("#>", index + 2)
            index = len(text) if end < 0 else end + 1
        elif char == "#" and not in_word and single_quotes:
            newline = text.find("\n", index)
            index = len(text) if newline < 0 else newline - 1
        elif char == "{" and word and word[-1] == "$":
            word.append(char)
            in_braced_variable = True
        elif char == "{" and word and word[-1].endswith("@") and not quoted_word:
            literal = powershell and not computed_word
            revision = _GIT_REVISION_SUFFIX.match(text, index) if literal else None
            if revision is not None:
                # ``@{u}``, ``HEAD@{1}``: git reads them, PowerShell runs nothing.
                word.append(revision[0])
                index = revision.end() - 1
            else:
                computed_word = True  # ``@{a=1}`` is a hashtable, not a literal revision
                flush_statement()
        elif char == "}" and in_braced_variable:
            word.append(char)
            in_braced_variable = False
        elif (
            char == "("
            and single_quotes
            and (tokens or called or word not in ([], ["$"], ["@"]))
            and not (
                powershell
                and not (tokens or called or quoted_word)
                and "".join(word).lower()
                in {"if", "elseif", "foreach", "for", "while", "until", "switch"}
            )
        ):
            # An argument subexpression: ``-Path (Join-Path ...)``, ``x,$(...)``.
            start = index
            if word and word[-1] in "$@":
                word.pop()
                start -= 1
            open_brackets.append(_Suspended(tokens, word, receives_pipe, called, start))
            tokens, word = [], []
            in_word = receives_pipe = called = quoted_word = computed_word = False
            variable_word = False
        elif char == ")" and open_brackets:
            close_bracket()
        elif char in _UNQUOTED_BREAKS:
            if char == "(":
                open_brackets.append(None)
            if char == "(" and word == ["$"]:
                word.clear()
                in_word = False
            flush_statement()
            previous = text[index - 1] if index else ""
            if char == "|" and following != "|" and previous != "|":
                receives_pipe = True
            if char == "&" and following != "&" and previous != "&":
                called = True
        elif char.isspace():
            flush_word()
        else:
            word.append(char)
            in_word = True
            variable_word |= char == "$"
        index += 1
    # An unclosed subexpression still leaves an unknown argument in its statement.
    while open_brackets:
        close_bracket()
    flush_statement()
    return statements


def _braced_variable_end(text: str, start: int) -> int:
    """Return the index of the ``}`` closing the ``${`` whose ``{`` is at *start*.

    A backtick escapes the next character, ``}`` included; an unclosed name runs to the end.
    """
    index = start + 1
    while index < len(text):
        if text[index] == "}":
            return index
        index += 2 if text[index] == _POWERSHELL_ESCAPE else 1
    return len(text) - 1


def _expand_here_string(body: str, embedded: list[str] | None) -> tuple[bool, bool]:
    """Find what an expandable ``@" "@`` here-string body runs and reads.

    :param body: The text between the opening and closing lines.
    :param embedded: Receives the text of each ``$( ... )`` in *body*.
    :returns: Whether *body* expands a variable and whether it runs a subexpression.
    """
    expands = runs = False
    position = 0
    while (found := body.find("$", position)) >= 0:
        position = found + 1
        ticks = len(body[:found]) - len(body[:found].rstrip("`"))
        if ticks % 2:
            continue  # ``$`` escaped by a backtick
        expands = True
        if body[position : position + 1] == "(":
            end = _closing_bracket(body, position)
            if embedded is not None:
                embedded.append(body[position + 1 : end])
            runs = True
            position = end + 1
    return expands, runs


def _closing_bracket(text: str, start: int) -> int:
    """Return the index of the ``)`` closing the ``(`` at *start*, or the text's last index.

    PowerShell parses a ``$( )`` body as code, so a bracket in its quotes, braced variable
    names or escapes does not count: ``"$(git ls-files ')'; x)"`` closes after ``x``.
    """
    depth = 0
    quote = ""
    index = start
    while index < len(text):
        char = text[index]
        if char == _POWERSHELL_ESCAPE and quote != "'":
            index += 2
            continue
        if quote and char == quote:
            quote = ""
        elif quote == "'":
            pass
        elif text.startswith("${", index):
            index = _braced_variable_end(text, index + 1)
        elif quote:
            if text.startswith("$(", index):
                index = _closing_bracket(text, index + 1)
        elif char in "'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return len(text) - 1


def _hidden_in_body(body: str) -> bool:
    """Whether a quoted ``$( )`` *body* has a comment or here-string the bracket scan skips."""
    return "#" in body or _HERE_STRING_START.search(body) is not None


def _powershell_literals(text: str) -> tuple[_PowerShellLiterals, str]:
    """Collect single top-level literal assignments and mask their non-command RHS."""
    if _HERE_STRING_IN_WORD.search(text) or _ODD_BRACED_VARIABLE.search(text):
        return {}, text  # the scan below could pair quotes the splitter reads as text
    literals: _PowerShellLiterals = {}
    seen: set[str] = set()
    masked: list[str] = []
    depth = boundary = end = 0
    indirect_write = _PS_INDIRECT_WRITE.search(text) is not None
    for token in _PS_LITERAL_SCAN.finditer(text):
        start = token.start()
        if start < end or token["comment"] is not None:
            continue
        word = token[0]
        if token["quoted"] is not None:
            if word.startswith(('"', '@"')):
                indirect_write |= "$(" in word
                seen.update(
                    match[0].lstrip("${").rstrip("}").lower()
                    for match in _VARIABLE_HEAD.finditer(word)
                )
        elif word in "({[":
            depth += 1
        elif word in ")}]":
            depth -= 1
        elif word in ";\n" and depth == 0:
            if word == ";" or not text[boundary:start].rstrip().endswith(("|", "&")):
                boundary = token.end()
        elif word.startswith("`"):
            indirect_write = True  # Escapes can hide a writer's name or split an assignment.
        elif word.startswith("@"):
            seen.add(word[1:].lower())
        elif word.startswith("$"):
            scope, _, name = (token["braced"] or token["plain"]).lower().rpartition(":")
            at_start = not text[boundary:start].strip()
            assignment = _PS_LITERAL_ASSIGNMENT.match(text, token.end()) if at_start else None
            if assignment is not None:
                value = assignment["value"]
                elements = tuple(
                    item[0][1:-1].replace(item[0][0] * 2, item[0][0])
                    for item in _PS_LITERAL_ELEMENT.finditer(value)
                )
                if depth == 0 and not scope and name not in seen:
                    literals[name] = (
                        elements[0]
                        if len(elements) == 1 and not value.startswith("@(")
                        else elements
                    )
                else:
                    literals.pop(name, None)
                masked.extend((text[end : assignment.start("value")], "$null"))
                end = assignment.end()
            elif (
                scope
                or _PS_OTHER_WRITE.match(text, token.end())
                or text[max(0, start - 2) : start] in ("++", "--")
            ):
                literals.pop(name, None)
            seen.add(name)
    if indirect_write:
        return {}, text  # the scan may have misread the text, so it is not rewritten either
    return literals, "".join([*masked, text[end:]])


def _analyze_text(
    text: str, escape: str, analysis: ShellAnalysis, depth: int, emit_all: bool = True
) -> None:
    if depth > _MAX_NESTING:
        analysis.unanalysable.append("the command nests shells too deeply")
        return
    if escape == _POWERSHELL_ESCAPE:
        text = normalize_punctuation(text)
    # PowerShell text (a PowerShell tool, or pwsh -Command); bash and cmd read ``$x`` differently.
    powershell = emit_all and escape == _POWERSHELL_ESCAPE
    if escape == _CMD_ESCAPE or powershell:
        # .NET and PowerShell spellings; in POSIX text they are only words, e.g. a grep pattern.
        for pattern, reason in _TEXT_HAZARDS:
            for match in pattern.finditer(text):
                message = reason.format(match=match.group(0).lstrip(")").rstrip("( \t"))
                if message not in analysis.unanalysable:
                    analysis.unanalysable.append(message)
    literals = None
    if powershell:
        literals, text = _powershell_literals(text)
    sources: dict[int, list[str]] = {}
    embedded: list[str] = []
    hazards: list[str] = []
    statements = _split_with_pipes(
        text, escape=escape, embedded=embedded, powershell=powershell, hazards=hazards
    )
    analysis.unanalysable.extend(
        reason for reason in hazards if reason not in analysis.unanalysable
    )
    for statement in statements:
        tokens = statement.tokens
        if escape == _CMD_ESCAPE:
            tokens = _cmd_statement(tokens)
        if (escape == _CMD_ESCAPE or powershell) and len(tokens) == 1:
            if _DRIVE_SWITCH.match(tokens[0]):
                tokens = ["cd", tokens[0]]  # ``D:`` switches to that drive
        source = sources.get(statement.level)
        if statement.piped and source is not None:
            tokens = _with_pipeline_targets(tokens, source, analysis)
        if statement.called and powershell:
            tokens = ["&", *tokens]  # the call operator runs what follows
        if tokens and (powershell or not _remember_literal(tokens, analysis)):
            _map_statement(tokens, analysis, depth, emit_all, literals=literals)
        sources[statement.level] = tokens
    for inner in embedded:
        if powershell:
            _analyze_text(inner, escape, analysis, depth + 1)
        elif escape == _POWERSHELL_ESCAPE and depth < _MAX_NESTING:
            _emit_posix_command(inner, analysis, depth + 1)


def _cmd_statement(tokens: list[str]) -> list[str]:
    """Read a cmd statement as its command: drop a ``for`` loop's ``do``, split ``rd/s/q``."""
    if len(tokens) > 1 and tokens[0].lower() == "do":
        tokens = tokens[1:]
    glued = _CMD_GLUED_SWITCHES.match(tokens[0])
    if glued is not None:
        tokens = [glued.group("verb"), glued.group("switches"), *tokens[1:]]
    return tokens


def _remember_literal(tokens: list[str], analysis: ShellAnalysis) -> bool:
    """Record a POSIX statement that only assigns literals, e.g. ``R=D:/repo``."""
    if not all(_ASSIGNMENT.match(token) for token in tokens):
        return False
    for token in tokens:
        name, value = token.split("=", 1)
        if _LITERAL_VALUE.match(value):
            analysis.literals[name] = value
        else:
            analysis.literals.pop(name, None)
    return True


def _with_literal_head(
    tokens: list[str], analysis: ShellAnalysis, literals: _PowerShellLiterals | None
) -> list[str]:
    """Expand a leading ``$NAME`` / ``${NAME}`` the same command set to a literal."""
    match = _VARIABLE_HEAD.match(tokens[0])
    if match is None:
        return tokens
    name = match["braced"] or match["plain"]
    value = analysis.literals.get(name) if literals is None else literals.get(name.lower())
    if not isinstance(value, str):
        return tokens
    return [value + tokens[0][match.end() :], *tokens[1:]]


def _powershell_assigned_value(tokens: list[str]) -> list[str] | None:
    """Return the value tokens of a PowerShell ``$x = ...`` statement, or ``None``."""
    head = tokens[0]
    if "=" in head:
        value = head.split("=", 1)[1]
        return ([value] if value else []) + tokens[1:]
    if len(tokens) > 1 and (operator := _POWERSHELL_ASSIGNMENT.match(tokens[1])):
        value = tokens[1][operator.end() :]
        return ([value] if value else []) + tokens[2:]
    return None


def _with_pipeline_targets(
    tokens: list[str], source: list[str], analysis: ShellAnalysis
) -> list[str]:
    """Give a target-less piped delete the paths its listing stage reads.

    ``Get-ChildItem x -Recurse | Remove-Item`` deletes under ``x`` recursively, so it is
    judged as ``Remove-Item -Recurse x``; input from any other stage is unanalysable.
    """
    name = _command_name(tokens[0])
    if name not in _REMOVE_VERBS or _remove_arguments(name, tokens[1:])[1]:
        return tokens
    source_name = _command_name(source[0])
    if source_name not in _ENUMERATOR_VERBS:
        analysis.unanalysable.append(f"{tokens[0]} deletes what {source[0]} sends it")
        return tokens
    recursive, paths = _remove_arguments(
        source_name, source[1:], value_parameters=_ENUMERATOR_VALUE_PARAMETERS
    )
    flags = ["-Recurse"] if recursive and not _remove_arguments(name, tokens[1:])[0] else []
    return [*tokens, *flags, "--", *(paths or ["."])]


def _command_name(token: str) -> str:
    """Return the casefolded basename of an executable token without its extension."""
    name = re.split(r"[\\/]", token)[-1].lower()
    for suffix in _EXECUTABLE_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def _env_split_argv(tokens: list[str]) -> list[str] | None:
    """Return the argv ``env -S '...' [args]`` runs, or ``None``.

    ``-S`` only splits its string into words, so ``&`` and ``;`` in it stay literal.
    """
    if _command_name(tokens[0]) != "env":
        return None
    for index, token in enumerate(tokens[1:], start=1):
        if token.startswith("--split-string="):
            string, rest = token.split("=", 1)[1], tokens[index + 1 :]
        elif token in ("-S", "--split-string") and index + 1 < len(tokens):
            string, rest = tokens[index + 1], tokens[index + 2 :]
        else:
            continue
        try:
            return [*shlex.split(string), *rest]
        except ValueError:
            return [*string.split(), *rest]
    return None


def _strip_command_prefix(tokens: list[str]) -> list[str] | None:
    """Return the command a wrapper (``env``, ``sudo``, ...) runs, or ``None`` without one."""
    stripped = list(tokens)
    while stripped and _ASSIGNMENT.match(stripped[0]):
        stripped = stripped[1:]
    if stripped and _command_name(stripped[0]) in _PREFIX_COMMANDS:
        name = _command_name(stripped[0])
        rest = stripped[1:]
        while rest and (rest[0].startswith("-") or _ASSIGNMENT.match(rest[0])):
            option = rest.pop(0)
            if option in _PREFIX_VALUE_OPTIONS.get(name, ()) and rest:
                rest.pop(0)
        if name == "timeout" and rest:
            rest = rest[1:]  # the duration
        stripped = rest
    return stripped if stripped != tokens else None


def _map_statement(
    tokens: list[str],
    analysis: ShellAnalysis,
    depth: int,
    emit_all: bool,
    *,
    literals: _PowerShellLiterals | None = None,
) -> None:
    powershell = literals is not None
    split_argv = _env_split_argv(tokens) if analysis.strip_prefixes else None
    if split_argv is not None:
        if split_argv and depth < _MAX_NESTING:
            _map_statement(split_argv, analysis, depth + 1, True)
        return
    inner = _strip_command_prefix(tokens) if analysis.strip_prefixes else None
    if inner is not None:
        if inner and depth < _MAX_NESTING:
            _map_statement(inner, analysis, depth + 1, True)
        return
    invoked = tokens[0] in (".", "&") and len(tokens) > 1
    if invoked:
        # Dot-sourcing and the call operator run the command that follows.
        tokens = tokens[1:]
    elif powershell and re.match(r"^\.[^\\/.]", tokens[0]):
        # ``."git" push`` dot-sources the quoted name; ``.\x.ps1`` stays a path.
        invoked = True
        tokens = [tokens[0][1:], *tokens[1:]]
    if powershell and not invoked and tokens[0].startswith("$"):
        # A PowerShell statement that starts with a variable is an expression, not a
        # command; only an assignment's value can run one (``$x = Remove-Item ...``).
        value = _powershell_assigned_value(tokens)
        if value:  # strictly shorter than the statement, so this recursion ends
            _map_statement(value, analysis, depth, emit_all, literals=literals)
        return
    expanded = _with_literal_head(tokens, analysis, literals)
    # ``G=git; $G push`` reads as ``$G push`` to the upstream policies, so emit it.
    literal_head = expanded is not tokens
    tokens = expanded
    glued = _CD_GLUED.match(tokens[0])
    if glued is not None:
        tokens = [glued.group("verb"), tokens[0][glued.end() :], *tokens[1:]]
    name = _command_name(tokens[0])
    arguments = tokens[1:]
    if tokens[0] == "$" or not name:
        return
    if powershell and "$" in name:
        analysis.unanalysable.append(f"{tokens[0]} names a command that cannot be checked")
        return
    if not powershell and tokens[0].startswith("$") and "=" not in tokens[0]:
        return  # The upstream policy judges POSIX variable heads.
    has_path_head = re.search(r"[\\/]", tokens[0]) is not None
    if literals is not None and name in _ARGUMENT_GATED:
        arguments = _expand_splats(name, arguments, literals, analysis)
    if name in _OPAQUE_VERBS and not has_path_head:  # ``./start`` is a script, not the alias
        analysis.unanalysable.append(f"{name} runs code that cannot be analysed")
    elif powershell and name in _FOREACH_VERBS and any(map(_RISKY_METHOD.match, arguments)):
        method = next(filter(_RISKY_METHOD.match, arguments))
        analysis.unanalysable.append(f"{tokens[0]} {method} calls {method}() on what it is sent")
    elif name in _DISK_VERBS or (name == "format" and any(map(_DRIVE_ARGUMENT.match, arguments))):
        analysis.disk_destruction.append(" ".join(tokens))
    elif name in _REMOVE_VERBS:
        _map_remove(name, arguments, analysis, literals=literals)
    elif name in _CD_VERBS:
        _map_change_directory(name, arguments, analysis)
    elif name in _POP_VERBS:
        analysis.commands.append("popd")
    elif name == "cmd":
        _map_cmd(arguments, analysis, depth)
    elif name in _POWERSHELL_HOSTS:
        _map_powershell_host(arguments, analysis, depth)
    elif name == "wsl":
        _map_wsl(arguments, analysis, depth)
    elif name in _SHELL_INTERPRETERS:
        _map_shell_interpreter(name, arguments, analysis, depth)
    else:
        converted = _convert_git_paths(arguments, analysis) if name == "git" else arguments
        translated = literal_head or name != tokens[0] or converted != arguments
        if (emit_all or translated) and not (analysis.skip_path_heads and has_path_head):
            analysis.commands.append(shlex.join([name, *converted]))
        _map_indirect_delete(name, arguments, analysis, depth)


def separator_index(arguments: Sequence[str]) -> int:
    """Return the index of the ``--`` that ends *arguments*' options, or ``len(arguments)``.

    A ``--`` right after an option may be that option's value (``rg -e --``, ``gh api -p
    --``), so it ends the options only after an argument that does not start with ``-``.
    Which options take a value differs per tool; this rule needs no list and over-asks.
    """
    for index, argument in enumerate(arguments):
        if argument == "--" and not (index and arguments[index - 1].startswith("-")):
            return index
    return len(arguments)


def _expand_splats(
    name: str, arguments: list[str], literals: _PowerShellLiterals, analysis: ShellAnalysis
) -> list[str]:
    expanded: list[str] = []
    for argument in arguments:
        # Judged on the values so far: a literal ``$o = '-e'`` before ``--`` makes it a value.
        options_end = separator_index(expanded) < len(expanded)
        if isinstance(argument, _Splat):
            value = literals.get(argument[1:].lower())
            if value is not None:
                expanded.extend((value,) if isinstance(value, str) else value)
                continue
        elif isinstance(argument, _VariableArgument) and name in _VARIABLE_GATED:
            # Before ``--`` a variable's text may be an option such as ``--output=x``.
            variable = _VARIABLE_HEAD.fullmatch(argument)
            value = (
                literals.get((variable["braced"] or variable["plain"]).lower())
                if variable
                else None
            )
            if isinstance(value, str):
                expanded.append(value)
                continue
            if options_end:
                expanded.append(argument)
                continue
        elif not isinstance(argument, _ComputedArgument):
            expanded.append(argument)
            continue
        analysis.unanalysable.append(f"{name} gets arguments from {argument}")
        expanded.append(argument)
    return expanded


def _map_indirect_delete(
    name: str, arguments: list[str], analysis: ShellAnalysis, depth: int
) -> None:
    """Add the recursive delete a ``find`` action or an interpreter one-liner performs.

    ``find x -delete`` / ``find x -exec rm {} +`` delete everything under ``x``, so they
    are judged as ``rm -rf x``. Interpreter code such as ``python -c "shutil.rmtree(p)"``
    deletes a target this parser cannot name, so it is judged like
    ``Remove-Item -Recurse $path``: a recursive delete of an unknown target.
    """
    if name == "find" and _find_deletes(arguments, analysis, depth):
        _map_remove("rm", ["-Recurse", "--", *(_find_roots(arguments) or ["."])], analysis)
    elif name == "robocopy":
        _map_robocopy(arguments, analysis)
    elif any(map(_DELETE_API.search, _interpreter_code(name, arguments))):
        analysis.commands.append("rm -rf")


def _map_robocopy(arguments: list[str], analysis: ShellAnalysis) -> None:
    """Judge ``robocopy /MIR`` or ``/PURGE`` as a recursive delete of the destination,
    and ``/MOVE`` as one of the source."""
    switches = {argument.lower() for argument in arguments if argument.startswith("/")}
    paths = [argument for argument in arguments if not argument.startswith("/")]
    deleted = []
    if switches & _ROBOCOPY_PURGE:
        deleted.append(paths[1] if len(paths) > 1 else ".")
    if switches & _ROBOCOPY_MOVE and paths:
        deleted.append(paths[0])
    if deleted:
        _map_remove("rm", ["-Recurse", "--", *deleted], analysis)


def _find_roots(arguments: list[str]) -> list[str]:
    """Return the starting points of a ``find`` command line."""
    index = 0
    while index < len(arguments) and _FIND_LEADING_OPTIONS.match(arguments[index]):
        index += 2 if arguments[index] == "-D" else 1
    roots: list[str] = []
    for token in arguments[index:]:
        if token.startswith(("-", "(", "!", "\\(", "\\!")):
            break
        roots.append(token)
    return roots


def _find_deletes(arguments: list[str], analysis: ShellAnalysis, depth: int) -> bool:
    """Whether ``find`` deletes what it matches; also judge any other ``-exec`` command."""
    for index, token in enumerate(arguments):
        if token == "-delete":
            return True
        if token in _FIND_EXEC_ACTIONS and index + 1 < len(arguments):
            clause = arguments[index + 1 :]
            if _command_name(clause[0]) in _DELETE_COMMANDS:
                return True
            if depth < _MAX_NESTING:
                _map_statement(clause, analysis, depth + 1, False)
    return False


def _interpreter_code(name: str, arguments: list[str]) -> list[str]:
    """Return the code strings an interpreter call runs inline, e.g. ``python -c CODE``."""
    flag = next((flag for head, flag in _CODE_FLAGS if head.match(name)), None)
    if flag is None:
        return []
    code: list[str] = []
    for index, token in enumerate(arguments):
        if flag.match(token) and index + 1 < len(arguments):
            code.append(arguments[index + 1])
        elif inline := _NODE_INLINE_CODE.match(token):
            code.append(inline.group("code"))
    return code


def _is_recursive_flag(token: str) -> bool:
    lowered = token.lower()
    if lowered.startswith("--"):
        return lowered == "--recursive"
    if not lowered.startswith("-") or len(lowered) < 2:
        return False
    body = lowered[1:]
    if "recurse".startswith(body):
        return True
    return body.isalpha() and len(body) <= 4 and "r" in body


def _map_remove(
    name: str,
    arguments: list[str],
    analysis: ShellAnalysis,
    *,
    literals: _PowerShellLiterals | None = None,
) -> None:
    recursive, targets = _remove_arguments(name, arguments)
    if literals is not None:
        resolved: list[str] = []
        for target in targets:
            match = _VARIABLE_HEAD.fullmatch(target)
            value = (
                literals.get((match["braced"] or match["plain"]).lower(), target)
                if match
                else target
            )
            resolved.extend((value,) if isinstance(value, str) else value)
        targets = resolved
    variables = [
        t
        for t in targets
        if (t.startswith("$") and not _ENVIRONMENT_REFERENCE.match(t))
        or _CMD_LOOP_VARIABLE.match(t)
    ]
    if variables:
        # A variable target (``$_``, ``$path``) is unknown: recursive deletes stay risky.
        targets = [t for t in targets if t not in variables]
        if not recursive and not targets:
            analysis.unanalysable.append(f"{name} deletes the target held in {variables[0]}")
    converted = [to_posix_path(target) for target in targets]
    separator = ["--"] if any(target.startswith("-") for target in converted) else []
    flags = ["-rf"] if recursive else []
    analysis.commands.append(shlex.join(["rm", *flags, *separator, *converted]))


def _remove_arguments(
    name: str,
    arguments: list[str],
    *,
    value_parameters: frozenset[str] = _POWERSHELL_VALUE_PARAMETERS,
) -> tuple[bool, list[str]]:
    """Return whether a delete or listing recurses, and the paths it names."""
    cmd_style = name in _CMD_REMOVE_VERBS or name == "dir"
    recursive = False
    targets: list[str] = []
    index = 0
    while index < len(arguments):
        token = arguments[index]
        lowered = token.lower()
        if token == "--":
            targets.extend(arguments[index + 1 :])
            break
        if cmd_style and _CMD_FLAGS.fullmatch(token):
            recursive = recursive or "/s" in lowered
        elif token.startswith("-") and ":" in token[2:]:
            # ``-Name:value`` binds the value to the parameter in one token.
            parameter, value = token.split(":", 1)
            if parameter.lower() in _POWERSHELL_PATH_PARAMETERS:
                targets.extend(part for part in value.split(",") if part)
            elif _is_recursive_flag(parameter):
                recursive = recursive or value.lower() not in ("$false", "0", "false")
        elif lowered in value_parameters:
            if lowered in _POWERSHELL_PATH_PARAMETERS and index + 1 < len(arguments):
                targets.append(arguments[index + 1])
            index += 1
        elif token.startswith("-") and len(token) > 1:
            recursive = recursive or _is_recursive_flag(token)
        else:
            targets.extend(part for part in token.split(",") if part)
        index += 1
    return recursive, targets


def _map_change_directory(name: str, arguments: list[str], analysis: ShellAnalysis) -> None:
    target: str | None = None
    index = 0
    while index < len(arguments):
        lowered = arguments[index].lower()
        if lowered in _POWERSHELL_PATH_PARAMETERS and index + 1 < len(arguments):
            target = arguments[index + 1]
            break
        parameter, colon, value = arguments[index].partition(":")
        if colon and value and parameter.lower() in _POWERSHELL_PATH_PARAMETERS:
            target = value  # ``-Path:C:\x`` binds the value in one token
            break
        if lowered == "/d" or arguments[index].startswith("-"):
            index += 1
            continue
        target = arguments[index]
        break
    verb = "pushd" if name in _PUSH_VERBS else "cd"
    posix_target = to_posix_path(target, keep_drive=analysis.keep_drive) if target else None
    analysis.commands.append(shlex.join([verb, *([posix_target] if posix_target else [])]))


def _convert_git_paths(arguments: list[str], analysis: ShellAnalysis) -> list[str]:
    converted: list[str] = []
    convert_next = False
    for token in arguments:
        if convert_next:
            token = to_posix_path(token, keep_drive=analysis.keep_drive)
        convert_next = token in _GIT_PATH_OPTIONS
        converted.append(token)
    return converted


def _join_command_tokens(tokens: list[str]) -> str:
    """Rebuild a command line from tokens; a single token is already a full command."""
    return tokens[0] if len(tokens) == 1 else subprocess.list2cmdline(tokens)


def _map_cmd(arguments: list[str], analysis: ShellAnalysis, depth: int) -> None:
    for index, token in enumerate(arguments):
        if _CMD_RUN_FLAG.match(token):
            glued = token[2:]
            inner = ([glued] if glued else []) + arguments[index + 1 :]
            if inner:
                _analyze_text(_join_command_tokens(inner), _CMD_ESCAPE, analysis, depth + 1)
            return


def _powershell_flag(token: str) -> str | None:
    """Return the lowercase body of a ``-flag`` / ``/flag`` token, or ``None``."""
    if len(token) > 1 and token[0] in "-/" and token[1].isalpha():
        return token[1:].lower()
    return None


def _map_powershell_host(arguments: list[str], analysis: ShellAnalysis, depth: int) -> None:
    index = 0
    while index < len(arguments):
        body = _powershell_flag(arguments[index])
        index += 1
        if body is None:
            _analyze_text(
                _join_command_tokens(arguments[index - 1 :]),
                _POWERSHELL_ESCAPE,
                analysis,
                depth + 1,
            )
            return
        if body in {"workingdirectory", "wd"}:
            analysis.unanalysable.append("-WorkingDirectory changes the working directory")
            index += 1
        elif "file".startswith(body):
            analysis.unanalysable.append("-File runs a script that cannot be analysed")
            return
        elif "command".startswith(body):
            inner = arguments[index:]
            if not inner or inner == ["-"]:
                analysis.unanalysable.append("the command is read from stdin")
            else:
                _analyze_text(_join_command_tokens(inner), _POWERSHELL_ESCAPE, analysis, depth + 1)
            return
        elif body == "ec" or "encodedcommand".startswith(body):
            _map_encoded_command(arguments[index : index + 1], analysis, depth)
            return
        elif body == "ep" or any(name.startswith(body) for name in _POWERSHELL_HOST_VALUE_FLAGS):
            index += 1


def _map_encoded_command(values: list[str], analysis: ShellAnalysis, depth: int) -> None:
    try:
        decoded = base64.b64decode(values[0], validate=True).decode("utf-16-le")
    except (IndexError, ValueError, binascii.Error):
        analysis.unanalysable.append("-EncodedCommand could not be decoded")
        return
    _analyze_text(decoded, _POWERSHELL_ESCAPE, analysis, depth + 1)


def _map_wsl(arguments: list[str], analysis: ShellAnalysis, depth: int) -> None:
    index = 0
    while index < len(arguments) and arguments[index].startswith("-"):
        flag = arguments[index]
        index += 1
        if flag in {"--", "-e", "--exec"}:
            break
        if flag == "--cd":
            analysis.unanalysable.append("wsl --cd changes the working directory")
            index += 1
        elif flag in {"-d", "--distribution", "-u", "--user", "--shell-type"}:
            index += 1
    inner = arguments[index:]
    if inner:
        _emit_posix_command(
            inner[0] if len(inner) == 1 else shlex.join(inner), analysis, depth + 1
        )


def _map_shell_interpreter(
    name: str, arguments: list[str], analysis: ShellAnalysis, depth: int
) -> None:
    # Local import: the upstream module is patched by this fork's registry.
    from omnigent.policies.builtins.orchestration import _interpreter_command_string

    parsed = _interpreter_command_string([name, *arguments])
    body, syntax_only = parsed if parsed is not None else (None, False)
    if body is not None and not syntax_only:  # else a script operand or ``-n``: nothing runs
        for index, token in enumerate(arguments[:-1]):
            if _SHELL_C_FLAG.fullmatch(token):
                _emit_posix_command(arguments[index + 1], analysis, depth + 1)
                return
    analysis.commands.append(shlex.join([name, *arguments]))


def _emit_posix_command(command: str, analysis: ShellAnalysis, depth: int) -> None:
    """Keep a POSIX inner command verbatim and also scan it for Windows forms."""
    analysis.commands.append(command)
    _analyze_text(command, _POWERSHELL_ESCAPE, analysis, depth, emit_all=False)
