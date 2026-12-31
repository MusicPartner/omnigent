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
import contextlib
import functools
import re
import shlex
import subprocess
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from itertools import accumulate

from omnigent.policies.windows_shell_redirections import (
    Statement,
    bash_statements,
    without_redirections,
)
from omnigent.policies.windows_shell_text import (
    RISKY_METHOD,
    closing_bracket,
    exact_powershell,
)
from omnigent.policies.windows_shell_variables import (
    COMMAND_KEYWORDS,
    OTHER_WRITER,
    RUNS_NOTHING,
    unknown_command,
    variable_arguments,
)

# Tools that run a shell command; a superset of the upstream SHELL_TOOLS on Windows.
WINDOWS_SHELL_TOOLS: frozenset[str] = frozenset(
    {"PowerShell", "powershell", "pwsh", "shell", "shell_command", "exec_command", "local_shell"}
)

_MAX_NESTING = 4
_MOST_BRACKETS = 100  # open at the same time in a substitution
_MOST_REPEATED = 500_000  # characters of values and ``-exec`` clauses, over all their uses
# The policies of one check read the same command, so the last readings are remembered.
_MOST_REMEMBERED = 32
_LONGEST_REMEMBERED = 64 * 1024  # characters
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
    [
        "env",
        "sudo",
        "doas",
        "nohup",
        "nice",
        "time",
        "command",
        "exec",
        "stdbuf",
        "timeout",
        "winpty",
    ]
)
_PREFIX_VALUE_OPTIONS = {
    "env": ("-u", "--unset", "-C", "--chdir"),
    "sudo": ("-u", "--user", "-g", "--group", "-C", "-D", "--chdir", "-h", "--host"),
    "doas": ("-u", "-C"),
    "nice": ("-n", "--adjustment"),
    "timeout": ("-s", "--signal", "-k", "--kill-after"),
}
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# The variables that hold a git setting; each one in the last is in single quotes.
_ALIAS_ASSIGNMENT = re.compile(r"GIT_CONFIG_(?:KEY_\d+=|PARAMETERS=.*')alias\.", re.I | re.S)
_POWERSHELL_HOSTS = frozenset({"powershell", "pwsh"})
# A shell that may run a string of the text it is named in.
_OTHER_SHELL = re.compile(
    rf"\b(?:{'|'.join(sorted({'cmd', 'wsl'} | _POWERSHELL_HOSTS | _SHELL_INTERPRETERS))})\b", re.I
)
_BRACKET = re.compile(r"[()]")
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
        re.compile(r"\[\s*(?:system\.)?io\.(?:directory|file)\s*\]\s*::\s*delete", re.I),
        "a direct .NET delete cannot be analysed",
    ),
    (
        # PowerShell method calls on a variable or a ``(...)`` expression that delete, move,
        # stop or run something.
        re.compile(rf"(?:\$[\w:]+|\))(?:\.\w+)*\.{RISKY_METHOD}\s*\(", re.I),
        "{match}() cannot be checked",
    ),
)
_RISKY_METHOD = re.compile(rf"^{RISKY_METHOD}$", re.I)
_FOREACH_VERBS = frozenset({"%", "foreach-object", "foreach"})
_ALIAS_VERBS = frozenset({"set-alias", "sal", "new-alias", "nal"})
_ALIAS_SWITCHES = ("force", "passthru", "whatif", "confirm")
# A path on PowerShell's ``function:`` drive, alone, in a comma list, bound to a parameter
# (``-Path:function:cd``) or provider-qualified (``...\Function::cd``).
_FUNCTION_PATH = re.compile(r"(?:^|[,:=\\])function:", re.I)
# The same drive as a variable: ``$function:cd`` or ``${function:cd..}``.
_FUNCTION_VARIABLE = re.compile(r"\$\{?(?:[\w.]*\\)?function:", re.I)
# Commands besides deletes and directory changes that use the item at a path, or build a path.
_ITEM_VERB = re.compile(
    r"(?:get|copy|move|rename|new|set|clear|invoke)-item|get-childitem|get-itemproperty"
    r"|(?:get|set|add|clear)-content|(?:resolve|convert|join)-path|gi|gci|ls|dir|copy|cp|cpi"
    r"|move|mv|mi|ren|rni|ni|si|cli|ii|gp|gc|cat|type|sc|ac|clc|rvpa"
)
# Commands whose arguments the policies read; a splatted or computed argument hides them.
_ARGUMENT_GATED = frozenset({"git", "gh", "glab"}) | _REMOVE_VERBS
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
# One or more types, e.g. ``[string]``, ``[int[]]`` or ``[List[string]]``.
_POWERSHELL_CAST = re.compile(r"(?:\[[\w.`+]+(?:\[[\w.`+,]*\])?\])+")
# PowerShell assignment operators: ``=``, ``+=``, ``??=`` and friends.
_POWERSHELL_ASSIGNMENT = re.compile(r"^(?:[-+*/%]|\?\?)?=")
# A literal value that a later statement may use as its command: no expansion or substitution.
_LITERAL_VALUE = re.compile(r"^[^$`]*$")
_VARIABLE_REFERENCE = r"\$(?:\{(?P<braced>[\w:]+)\}|(?P<plain>[\w:]+))"
_VARIABLE_HEAD = re.compile(_VARIABLE_REFERENCE)
# Options of ``gh api`` whose value is never read as an option.
_DATA_OPTIONS = (["--jq"], ["-q"], ["--template"], ["-t"], ["--header"], ["-H"])
_MOST_VALUES = 20  # of one variable
# Variables that only print something when they are the text of a ``pwsh -c``.
_POWERSHELL_OWN = frozenset({"psversiontable", "pshome", "host", "pid"})
_LOOK_UP = re.compile(r"-p?[vV]+\Z")  # ``command -v`` only says where a command is
_SPLAT = re.compile(r"@[A-Za-z_]\w*")
_PS_QUOTED_LITERAL = r"""(?:'(?:[^'$`]|'')*'|"(?:[^"$`]|"")*")"""
_PS_LITERAL_LIST = rf"{_PS_QUOTED_LITERAL}(?:[ \t]*,\s*{_PS_QUOTED_LITERAL})*"
# Inside ``@( )`` a line break separates elements like a comma does.
_PS_LITERAL_ARRAY = rf"{_PS_QUOTED_LITERAL}(?:[ \t]*(?:,|\r?\n)\s*{_PS_QUOTED_LITERAL})*"
# A git revision suffix such as the ``{u}`` of ``@{u}..HEAD`` or ``{1}`` of ``HEAD@{1}``.
_GIT_REVISION_SUFFIX = re.compile(r"\{(?:u|upstream|push|-?\d+)\}")

# PowerShell forms that cannot run a command, matched whole or not at all: a hashtable of plain
# values and the arguments of a method. No pattern backtracks into a part it has matched.
_PS_STRING = r"'[^'\r\n]*+'"
_PS_VALUE = (
    rf"(?>-?\d++(?:\.\d++)?+|{_PS_STRING}|\"(?:[^\"$\r\n]|\$(?!\())*+\"|\$\w++(?:\.\w++)*+"
    r"|\{[ ]?\$_\.\w++[ ]?\})"
)
# A listing's name is no key: the old reading takes it for the source of a pipe.
_PS_KEY = rf"(?!'?(?:{'|'.join(sorted(_ENUMERATOR_VERBS))})\b)(?:\w++|{_PS_STRING})"
# ``ForEach('Delete')`` calls the method it is given.
_PS_METHOD = r"\$\w++(?:\.\w++)++(?<!\.foreach)"


def _ps_table(value: str) -> str:
    """Pattern of a hashtable whose values match *value*."""
    entry = rf"{_PS_KEY}[ \t]*+=[ \t]*+{value}[ \t]*+(?:[;\r\n][\s;]*+|(?=\}}))"
    return rf"(?:\[(?:pscustomobject|ordered)\])?@\{{[\s;]*+(?:{entry})*+\}}"


def _ps_arguments(value: str) -> str:
    """Pattern of a method's ``( ... )`` whose arguments match *value*."""
    return rf"\([ \t]*+(?:{value}[ \t]*+(?:,[ \t]*+{value}[ \t]*+)*+)?+\)"


_PS_CALL = rf"(?:{_PS_METHOD}|\[(?:System\.)?Math\]::\w++){_ps_arguments(_PS_VALUE)}"
_PS_PLAIN_TABLE = re.compile(_ps_table(rf"(?>{_PS_VALUE}|{_ps_table(_PS_VALUE)})"), re.I | re.A)
_PS_PLAIN_METHOD = re.compile(_PS_METHOD, re.I | re.A)
_PS_PLAIN_ARGUMENTS = re.compile(_ps_arguments(rf"(?>{_PS_CALL}|{_PS_VALUE})"), re.I | re.A)
_PS_FORM_LIMIT = 4000
# Only switches may follow a form: the old reading looks for a command behind ``-x``.
_PS_FORM_END = re.compile(
    r"[ \t]*+,[ \t]*+[@A-Za-z]|(?:[ \t]++-[A-Za-z]++)*+[ \t]*+(?:\Z|[\r\n;|)}])"
)
# Where ``[ordered]@{`` is a hashtable. As an argument it is a word and a script block.
_PS_CAST_START = re.compile(r"(?:\A|[\n;{(])[ \t]*+(?:\$\w++[ \t]*+=[ \t]*+)?\Z")
# Text in which PowerShell may see a quote, comment, line end or argument where
# :func:`_split_with_pipes` does not. In a ``switch`` body ``[ordered]@{`` starts a clause.
# A static call may be one that only a question about its neighbour stops.
_PS_UNCERTAIN = re.compile(
    r"[^ \t\n]\#|`|@['\"]|--%|\r(?!\n)|\$\{|\bswitch\b|(?<![\[.]Math)\]\s*::"
    r"|[\u2018-\u201e\u2013-\u2015]",
    re.I,
)
_PS_LITERAL_ASSIGNMENT = re.compile(
    rf"[ \t]*=[ \t]*(?P<value>@\(\s*{_PS_LITERAL_ARRAY}\s*\)|{_PS_LITERAL_LIST})"
    r"(?=[ \t]*(?:[;\r\n}]|$)|[ \t]+#)"
)
_PS_LITERAL_ELEMENT = re.compile(_PS_QUOTED_LITERAL)
# What is only text, also with a ``$name`` in it: strings without ``$( )``, and a file's content.
_PS_TEXT_STRING = r"""(?:'(?:[^']|'')*+'|"(?:[^"$`]|\$(?!\()|"")*+")"""
_PS_TEXT_ARRAY = rf"@\(\s*+{_PS_TEXT_STRING}(?:[ \t]*+(?:,|\r?\n)\s*+{_PS_TEXT_STRING})*+\s*+\)"
_PS_FILE_TEXT = (
    rf"\[(?:System\.)?IO\.File\]::ReadAllText\([ \t]*+{_PS_TEXT_STRING}[ \t]*+\)(?:\.\w++)?+"
)
_PS_TEXT_END = re.compile(r"(?=[ \t]*(?:[;\r\n|]|\Z)|[ \t]+#)")
_PS_TEXT_ASSIGNMENT = re.compile(
    rf"[ \t]*=[ \t]*(?P<value>{_PS_TEXT_ARRAY}|{_PS_TEXT_STRING}|{_PS_FILE_TEXT})"
    rf"{_PS_TEXT_END.pattern}",
    re.I,
)
_PS_FILE_STATEMENT = re.compile(_PS_FILE_TEXT + _PS_TEXT_END.pattern, re.I)
_PS_HERE_STRING_PLACE = re.compile(r"\s*+(?P<assigned>\$\w++[ \t]*+=[ \t]*+)?+")
_PS_SOME_TEXT = "'text with a $value'"  # stands in for a statement that is only text
_PS_LITERAL_SCAN = re.compile(
    r"""(?P<comment>(?<![^\s;|&(){}])(?:<\#[\s\S]*?(?:\#>|\Z)|\#[^\n]*))"""
    r"|(?P<here>@'[ \t]*+\r?\n)"
    rf"""|(?P<quoted>'(?:[^']|'')*'|"(?:[^"`]|`[\s\S]|"")*")"""
    rf"|{_VARIABLE_REFERENCE}|{_SPLAT.pattern}|`(?:\r?\n|[\s\S])|[;\n(){{}}\[\]]"
)
_PS_VARIABLE_LIST = re.compile(r"(?:[ \t]*+,[ \t]*+\$(?:\{[\w:]++\}|[\w:]++))*+[ \t]*+")
_PS_OTHER_WRITE = re.compile(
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
# The arguments of :func:`_map_statement` for a command that starts another shell.
_NestedShell = tuple[Statement, int, bool, _PowerShellLiterals | None]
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
# ``//s``: Git Bash passes ``/s`` on to a Windows program.
_DOUBLED_SWITCH = re.compile(r"^/(/[A-Za-z?](?:[/:].*)?)$")
_CMD_COMPARISONS = frozenset({"==", "equ", "neq", "lss", "leq", "gtr", "geq"})
_MOST_CMD_CONDITIONS = 50  # in one statement
_CMD_FLAGS = re.compile(r"^(?:/[sqfpa](?::\w+)?)+$", re.I)
# Git Bash spells it ``//c``, so that it is not taken for a path.
_CMD_RUN_FLAG = re.compile(r"^//?[ckr]", re.I)
_CD_GLUED = re.compile(r"^(?P<verb>cd|chdir)(?=\.\.|[\\/])", re.I)
_SHELL_C_FLAG = re.compile(r"^-[A-Za-z]*c[A-Za-z]*$")
# ``-euo``: the name of a shell option follows, as behind a bare ``-o``.
_SHELL_NAMED_OPTION = re.compile(r"([-+])([A-Za-z]+)([oO])")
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
    r"|(?:^|[;{\n])\s*\.\s*[\"']",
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
    # What the Bash text sets a variable to, e.g. ``R="D:/repo"``; ``None`` if not a literal.
    literals: dict[str, list[str | None]] = field(default_factory=dict)
    other_writer: bool = False  # it may also set one in a way that is not read
    embedded: bool = False  # the text comes from a substitution in the text read before
    # Whether PowerShell text is read as :func:`exact_powershell` spells it; ``None``: both ways.
    exact: bool | None = None
    # Commands that start another shell and only show without redirections and wrappers. They
    # are read last, so that nothing they add changes what the text itself is read as.
    nested: list[_NestedShell] = field(default_factory=list)
    seen: set[tuple[bool, bool, bool, tuple[str, ...]]] = field(default_factory=set)
    # Texts of nested shells that were read with the literals known now, and how.
    read: set[tuple[str, int, bool | None, bool, bool, str]] = field(default_factory=set)
    repeated: list[int] = field(default_factory=lambda: [0])  # see :meth:`may_repeat`

    def may_repeat(self, value: str | Sequence[str]) -> bool:
        """Count a text that is read at each of its uses; ask when they are too much together."""
        reason = "the command repeats too much text"
        if self.repeated[0] <= _MOST_REPEATED:
            self.repeated[0] += len(value) if isinstance(value, str) else sum(map(len, value))
            return True
        if reason not in self.unanalysable:
            self.unanalysable.append(reason)
        return False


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
        similar wrappers and in ``$(...)``, for policies whose own parser does not.
    :param skip_path_heads: Leave statements whose executable is a drive path
        to the upstream policy, which asks about them itself.
    :param keep_drive: Spell directory-change targets as ``/<drive>/...`` (see
        :func:`to_posix_path`) so a policy can tell drives apart.
    :returns: The derived POSIX statements plus anything unanalysable.
    """
    if not isinstance(command, str):
        parts = tuple(str(part) for part in command)
        command = parts[0] if len(parts) == 1 else parts
    length = len(command) if isinstance(command, str) else sum(map(len, command))
    read = _read_command if length <= _LONGEST_REMEMBERED else _read_command.__wrapped__
    commands, unanalysable, disk_destruction = read(
        command, powershell, skip_path_heads, strip_prefixes, keep_drive
    )
    # Callers add to these lists, so each gets its own.
    return ShellAnalysis(list(commands), list(unanalysable), list(disk_destruction))


@functools.lru_cache(maxsize=_MOST_REMEMBERED)
def _read_command(
    command: str | tuple[str, ...],
    powershell: bool,
    skip_path_heads: bool,
    strip_prefixes: bool,
    keep_drive: bool,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Return the three findings of :func:`analyze_command`; they depend on nothing else."""
    analysis = ShellAnalysis(
        skip_path_heads=skip_path_heads,
        strip_prefixes=strip_prefixes,
        keep_drive=keep_drive,
    )
    if isinstance(command, str):
        if not powershell:
            _add_variable_arguments(command, analysis)
        _analyze_text(command, _POWERSHELL_ESCAPE, analysis, 0, powershell)
    elif command:
        _check_git_alias(list(command), analysis)
        _map_statement(list(command), analysis, 0, powershell)
    for tokens, depth, emit_all, literals in analysis.nested:  # grows while it is read
        before = _findings(analysis)
        _map_statement(tokens, analysis, depth, emit_all, literals=literals)
        if tokens.piped:
            _check_piped_shell(tokens, analysis, before)
    for line in dict.fromkeys(analysis.commands):  # with variables and ``@name`` filled in
        with contextlib.suppress(ValueError):
            _check_git_alias(shlex.split(line), analysis)
    return tuple(analysis.commands), tuple(analysis.unanalysable), tuple(analysis.disk_destruction)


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
    :param only_string: It is one quoted string and nothing else.
    """

    tokens: list[str]
    piped: bool
    called: bool
    level: int
    only_string: bool


@dataclass
class _Suspended:
    """A statement paused while the subexpression in its argument is split."""

    tokens: list[str]
    word: list[str]
    receives_pipe: bool
    called: bool


class _Splat(str):
    """An unquoted PowerShell ``@name`` argument."""


class _ComputedArgument(str):
    """A PowerShell argument containing a subexpression or hashtable syntax."""


def _split_with_pipes(
    text: str,
    *,
    escape: str,
    embedded: list[str] | None = None,
    powershell: bool = False,
    forms: bool = False,
    exact: bool = False,
) -> list[_Statement]:
    """Like :func:`split_statements`, flagging statements that read a single ``|``'s output
    and statements that follow a single ``&`` (PowerShell's call operator).

    In PowerShell, a ``( ... )``, ``$( ... )`` or ``@( ... )`` argument stays in its
    statement as ``$(...)``, an unknown value like a ``$variable``; the
    statements inside it are returned separately, one level deeper. So does the
    command after ``& (``: ``& (gcm git) push`` runs a computed command.

    :param embedded: Receives the text of each ``$( ... )`` inside a double-quoted
        string, which PowerShell and POSIX shells run.
    :param forms: Read each :data:`_PS_PLAIN_TABLE` and :data:`_PS_PLAIN_ARGUMENTS` as one
        computed argument. Text with any other hashtable is read without: it may hold a
        command that only a question about its neighbour stops.
    :param exact: *text* is what :func:`exact_powershell` wrote, where ``""`` in a string is a
        quote. Any other text may be Bash, which joins two strings there.
    """
    statements: list[_Statement] = []
    doubled: list[int] = []  # where the word has a quote that was written as ``""``
    receives_pipe = False
    called = False
    tokens: list[str] = []
    word: list[str] = []
    in_word = quoted_word = computed_word = False
    # Whether the word, and the statement so far, consist of quoted text only.
    string_word = only_string = False
    in_braced_variable = False
    quote: str | None = None
    single_quotes = escape == _POWERSHELL_ESCAPE
    # One entry per open ``(``: the paused statement, or ``None`` for a grouping bracket.
    open_brackets: list[_Suspended | None] = []
    level = 0  # how many of them are paused statements

    def flush_word() -> None:
        nonlocal in_word, quoted_word, computed_word, only_string
        if in_word:
            only_string = string_word and not tokens
            token = "".join(word)
            if powershell and computed_word:
                token = _ComputedArgument(token)
            elif powershell and not quoted_word and _SPLAT.fullmatch(token):
                token = _Splat(token)
            tokens.append(token)
            word.clear()
            in_word = quoted_word = computed_word = False

    def flush_statement() -> None:
        nonlocal receives_pipe, called
        flush_word()
        if tokens:
            statements.append(_Statement(list(tokens), receives_pipe, called, level, only_string))
            tokens.clear()
            receives_pipe = False
            called = False

    def close_bracket() -> None:
        """Close the innermost ``(``, resuming its paused statement if it has one."""
        nonlocal tokens, word, in_word, computed_word, string_word, receives_pipe, called, level
        flush_statement()
        suspended = open_brackets.pop()
        if suspended is None:
            return
        level -= 1
        tokens, word = suspended.tokens, suspended.word
        receives_pipe, called = suspended.receives_pipe, suspended.called
        word.append(_SUBEXPRESSION)
        in_word = computed_word = True
        string_word = False

    def plain_form() -> re.Match[str] | None:
        """Match the form that cannot run a command and starts at *index*."""
        pattern = _PS_PLAIN_ARGUMENTS if char == "(" else _PS_PLAIN_TABLE
        form = pattern.match(text, index, index + _PS_FORM_LIMIT)
        if (
            form is None
            or in_braced_variable
            or "function:" in form[0].lower()
            or _PS_FORM_END.match(text, form.end()) is None
        ):
            return None
        before = text[index - 1 : index]
        if char == "(":
            if quoted_word or computed_word:
                return None
            starts = _PS_PLAIN_METHOD.fullmatch("".join(word)) is not None
        elif tokens and _command_name(tokens[0]) in _ENUMERATOR_VERBS:
            return None  # the table may choose what the listing sends on
        elif char == "@":
            starts = before in " \t\n(;{|" or (before == "," and not quoted_word)
        else:  # after ``foo a,`` and a line break the arguments go on
            goes_on = bool(statements) and statements[-1].tokens[-1].endswith(",")
            start = _PS_CAST_START.search(text, max(0, index - 200), index)
            starts = start is not None and not goes_on
        return form if starts else None

    index = 0
    while index < len(text):
        char = text[index]
        following = text[index + 1] if index + 1 < len(text) else ""
        if quote is not None:
            if exact and char == following == quote == '"':
                doubled.append(len(word))
                word.append(char)
                index += 1
            elif char == quote:
                quote = None
                if len(doubled) % 2:  # one without its pair would hide what follows
                    for position in doubled:
                        word[position] = ""
                doubled.clear()
            elif quote == '"' and single_quotes and char == "$" and following == "(":
                end = closing_bracket(text, index + 1)
                if embedded is not None:
                    embedded.append(text[index + 2 : end])
                word.append(text[index : end + 1])
                computed_word = True
                index = end
            elif char == escape and quote == '"' and following:
                word.append(following)
                index += 1
            else:
                word.append(char)
        elif forms and char in "@[(" and (form := plain_form()) is not None:
            word.append(_SUBEXPRESSION if char == "(" else form[0].partition("{")[0])
            in_word = computed_word = True
            string_word = False
            index = form.end() - 1
        elif char == '"' or (char == "'" and single_quotes):
            quote = char
            string_word = string_word or not in_word
            in_word = quoted_word = True
        elif char == escape and following:
            if following != "\n":
                word.append(following)
                in_word = quoted_word = True
                string_word = False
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
                and len(word) <= len("foreach")
                and "".join(word).lower()
                in {"if", "elseif", "foreach", "for", "while", "until", "switch"}
            )
        ):
            # An argument subexpression: ``-Path (Join-Path ...)``, ``x,$(...)``.
            if word and word[-1] in "$@":
                word.pop()
            open_brackets.append(_Suspended(tokens, word, receives_pipe, called))
            level += 1
            tokens, word = [], []
            in_word = receives_pipe = called = quoted_word = computed_word = False
        elif char == ")" and open_brackets:
            close_bracket()
        elif char == "{" and word and word[-1].endswith("@") and not quoted_word:
            literal = powershell and not computed_word
            revision = _GIT_REVISION_SUFFIX.match(text, index) if literal else None
            if revision is not None:
                word.append(revision[0])  # ``@{u}``, ``HEAD@{1}``: git reads them, nothing runs
                index = revision.end() - 1
            elif forms:
                return _split_with_pipes(
                    text, escape=escape, embedded=embedded, powershell=powershell, exact=exact
                )
            else:
                computed_word = True  # ``@{a=1}`` is a hashtable, not a literal revision
                flush_statement()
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
            string_word = False
        index += 1
    # An unclosed subexpression still leaves an unknown argument in its statement.
    while open_brackets:
        close_bracket()
    flush_statement()
    return statements


def _powershell_literals(text: str, *, exact: bool) -> tuple[_PowerShellLiterals, str]:
    """Collect single top-level literal assignments and mask their non-command RHS.

    An *exact* text has no here-string left: ``@'`` there is a word with a string in it.
    """
    literals: _PowerShellLiterals = {}
    seen: set[str] = set()
    masked: list[str] = []
    depth = boundary = end = list_end = closing = 0
    written = False
    indirect_write = _PS_INDIRECT_WRITE.search(text) is not None

    def mask(value_start: int, value_end: int, stand_in: str) -> None:
        nonlocal end
        if "function:" in text[value_start:value_end].lower():  # judged as it stands
            stand_in = text[value_start:value_end]
        masked.extend((text[end:value_start], stand_in))
        end = value_end

    position = 0
    while token := _PS_LITERAL_SCAN.search(text, max(position, end)):
        start, position = token.span()
        if token["comment"] is not None:
            continue
        word = token[0]
        if token["here"] is not None:
            place = None if exact else _PS_HERE_STRING_PLACE.fullmatch(text, boundary, start)
            if 0 <= closing < token.end() - 1:  # else it is still ahead, or there is none
                closing = text.find("\n'@", token.end() - 1)
            if place and closing >= 0 and _PS_TEXT_END.match(text, closing + 3):
                mask(start, closing + 3, "$null" if place["assigned"] else _PS_SOME_TEXT)
            else:  # read on at its quote, so that no second assignment is taken for text
                indirect_write |= exact or closing < 0
                position = start + 1
        elif token["quoted"] is not None:
            if word.startswith('"'):
                indirect_write |= "$(" in word
                seen.update(
                    match[0].lstrip("${").rstrip("}").lower()
                    for match in _VARIABLE_HEAD.finditer(word)
                )
        elif word == "[" and (
            (read := _PS_FILE_STATEMENT.match(text, start)) and not text[boundary:start].strip()
        ):
            mask(start, read.end(), _PS_SOME_TEXT)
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
            if start >= list_end:  # else in the list of the last one, and written if that is
                variables = _PS_VARIABLE_LIST.match(text, token.end())
                assert variables is not None  # it matches an empty text too
                list_end = variables.end()
                written = _PS_OTHER_WRITE.match(text, list_end) is not None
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
                if not any(map(_FUNCTION_PATH.search, elements)):  # else judged as it stands
                    masked.extend((text[end : assignment.start("value")], "$null"))
                    end = assignment.end()
            elif scope or written or text[max(0, start - 2) : start] in ("++", "--"):
                literals.pop(name, None)
                if at_start and (kept := _PS_TEXT_ASSIGNMENT.match(text, token.end())):
                    seen.update(
                        (used["braced"] or used["plain"]).lower()
                        for used in _VARIABLE_HEAD.finditer(kept["value"])
                    )
                    mask(kept.start("value"), kept.end("value"), "$null")
            seen.add(name)
    return ({} if indirect_write else literals), "".join([*masked, text[end:]])


def _analyze_text(
    text: str, escape: str, analysis: ShellAnalysis, depth: int, emit_all: bool = True
) -> None:
    if depth > _MAX_NESTING:
        analysis.unanalysable.append("the command nests shells too deeply")
        return
    if escape != _POWERSHELL_ESCAPE or not emit_all or analysis.exact is False:
        _read_text(text, escape, analysis, depth, emit_all)
        return
    exact, doubts = exact_powershell(
        normalize_punctuation(text), unescape=_OTHER_SHELL.search(text) is not None
    )
    if analysis.exact:
        _read_text(exact, escape, analysis, depth, emit_all)
    else:
        found = []
        for spelling, is_exact in ((exact, True), (text, False)):  # the stricter one counts
            reading = replace(
                analysis, commands=[], unanalysable=[], disk_destruction=[], exact=is_exact
            )
            _read_text(spelling, escape, reading, depth, emit_all)
            results = (reading.commands, reading.unanalysable, reading.disk_destruction)
            if results not in found:
                found.append(results)
        for commands, unanalysable, disk_destruction in found:
            analysis.commands.extend(commands)
            analysis.unanalysable.extend(unanalysable)
            analysis.disk_destruction.extend(disk_destruction)
    for doubt in doubts:  # ``$f.Delete()`` is already reported with its receiver
        if not any(reason.endswith(doubt) for reason in analysis.unanalysable):
            analysis.unanalysable.append(doubt)


def _read_text(
    text: str, escape: str, analysis: ShellAnalysis, depth: int, emit_all: bool
) -> None:
    forms = _PS_UNCERTAIN.search(text) is None
    written = text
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
        literals, text = _powershell_literals(text, exact=analysis.exact is True)
    sources: dict[int, list[str]] = {}
    embedded: list[str] = []
    split = _split_with_pipes(
        text,
        escape=escape,
        embedded=embedded,
        powershell=powershell,
        forms=forms and powershell,
        exact=powershell and analysis.exact is True,
    )
    bash = escape == _POWERSHELL_ESCAPE and not powershell
    plain = _plain_statements(written if bash else text, escape, analysis, powershell, embedded)
    for words in plain:  # without the text of a here-document
        _check_git_alias(words, analysis)
    if bash:  # a loop or a function also runs with what is set further down
        analysis.other_writer |= OTHER_WRITER.search(written) is not None
        for words in (*(statement.tokens for statement in split), *plain):
            _remember_literals(words, analysis)
    # Bash goes on with a string at ``\"``, where the splitter ends it: ``"\"(start|stop)\""``.
    start_is_text = bash and not any(
        _command_name(word) == "start" for words in plain for word in words
    )
    for statement in split:
        tokens = statement.tokens
        if (
            literals is not None
            and statement.only_string
            and not statement.called
            and sources.get(statement.level) != ["."]
        ):
            # PowerShell prints a string; what a subexpression in it runs is in ``embedded``.
            _check_function_drive(tokens, analysis, literals)
            sources[statement.level] = tokens
            continue
        if start_is_text and statement.level and tokens == ["start"]:
            sources[statement.level] = tokens
            continue
        behind: list[list[str]] = []
        if escape == _CMD_ESCAPE:
            tokens, *behind = _cmd_readings(tokens, analysis)
        elif powershell and len(tokens) == 1 and _DRIVE_SWITCH.match(tokens[0]):
            tokens = ["cd", tokens[0]]  # ``D:`` switches to that drive
        source = sources.get(statement.level)
        if statement.piped and source is not None:
            if literals is not None:  # an item command also takes its path from the pipe
                _check_function_drive([*tokens, *source], analysis, literals)
            tokens = _with_pipeline_targets(tokens, source, analysis)
        if statement.called and powershell:
            tokens = ["&", *tokens]  # the call operator runs what follows
        if tokens and (powershell or not all(map(_ASSIGNMENT.match, tokens))):
            before = _findings(analysis)
            analysis.seen.add((emit_all, powershell, statement.piped, tuple(tokens)))
            _map_statement(tokens, analysis, depth, emit_all, literals=literals)
            if escape == _POWERSHELL_ESCAPE and not powershell:
                behind = _behind_bash_keywords(tokens)
            for reading in behind:
                _map_statement(reading, analysis, depth, emit_all)
            if statement.piped:
                _check_piped_shell(tokens, analysis, before)
        sources[statement.level] = tokens
    for nested in _nested_shells(plain, analysis, literals):
        if (key := (emit_all, powershell, nested.piped, tuple(nested))) not in analysis.seen:
            analysis.seen.add(key)
            analysis.nested.append((nested, depth, emit_all or nested.broken, literals))
    outer, analysis.embedded = analysis.embedded, True
    for inner in embedded:
        if powershell:
            _analyze_text(inner, escape, analysis, depth + 1)
        elif escape == _POWERSHELL_ESCAPE and depth < _MAX_NESTING:
            levels = accumulate(1 if bracket == "(" else -1 for bracket in _BRACKET.findall(inner))
            deep = any(
                level > _MOST_BRACKETS for level in levels
            )  # each level reads the rest again
            _emit_posix_command(inner, analysis, _MAX_NESTING if deep else depth + 1)
        elif escape == _POWERSHELL_ESCAPE:
            analysis.commands.append(inner)
            reason = "the command nests substitutions too deeply"
            if reason not in analysis.unanalysable:
                analysis.unanalysable.append(reason)
    analysis.embedded = outer


def _check_piped_shell(tokens: list[str], analysis: ShellAnalysis, before: int) -> None:
    """Report a shell that runs the text it is sent.

    :param before: The findings before *tokens* were mapped.
    """
    tokens = tokens[1:] if tokens[0] == "&" and tokens[1:] else tokens
    name = _command_name(tokens[0])
    if name == "cmd" or name in _POWERSHELL_HOSTS:
        runs = _findings(analysis) == before
    else:
        runs = name in _SHELL_INTERPRETERS and _reads_commands(tokens[1:])
    reason = f"{name} runs the text it is sent"
    if runs and reason not in analysis.unanalysable:
        analysis.unanalysable.append(reason)


def _reads_commands(arguments: list[str]) -> bool:
    """Whether ``bash`` runs its input: it gets no script and no ``-c``, or a ``-s``."""
    index = 0
    while index < len(arguments):
        option = arguments[index]
        index += 1
        if option in ("-", "--"):
            return index == len(arguments)
        if not option.startswith(("-", "+")):
            return option == "/dev/stdin"
        if option.startswith("--"):
            if option in ("--version", "--help"):
                return False
            index += option in ("--rcfile", "--init-file")
        elif "c" in option or "n" in option:
            return False
        elif "s" in option:
            return True
        else:
            index += option[-1] in "oO"  # the name of a shell option follows
    return True


def _plain_statements(
    text: str, escape: str, analysis: ShellAnalysis, powershell: bool, embedded: list[str]
) -> list[Statement]:
    """Return the statements of *text* without redirections.

    :param embedded: See :func:`bash_statements`.
    """
    if escape == _POWERSHELL_ESCAPE and not powershell:
        # The other policies ask about an unquoted substitution themselves.
        return bash_statements(text, embedded if analysis.strip_prefixes else None)
    statements: list[Statement] = []
    for statement in _split_with_pipes(
        without_redirections(text, powershell=powershell),
        escape=escape,
        powershell=powershell,
        exact=powershell and analysis.exact is True,
    ):
        cmd = escape == _CMD_ESCAPE
        for words in _cmd_readings(statement.tokens, analysis) if cmd else [statement.tokens]:
            statements.append(Statement(words))
            statements[-1].piped = statement.piped
    return statements


def _nested_shells(
    statements: list[Statement], analysis: ShellAnalysis, literals: _PowerShellLiterals | None
) -> Iterator[Statement]:
    """Yield the commands that start another shell, that a variable names, or that a
    redirection breaks up; all of them without wrappers."""
    from omnigent.policies.builtins import _shell

    for words in statements:
        tokens = _shell.real_invocation_tokens(words)
        if not tokens:
            continue
        readings = _with_literal_head(tokens, analysis, literals)
        if literals is not None:
            tokens = readings[0] if readings else tokens
            if tokens[0].startswith("$"):
                tokens = _powershell_assigned_value(tokens) or tokens
        else:
            # :func:`bash_statements` has seen a substitution already, and knows what is data.
            looks_up = words[0] == "command" and _LOOK_UP.match(words[1])
            if len(tokens) == 1 and not (words.value or analysis.embedded or looks_up):
                _variable_texts(tokens[0], analysis, literals)  # asks if it is not known
            if readings:
                yield Statement(tokens)
        for _ in range(_MAX_NESTING):  # ``env -S "..."`` holds words, which may be a wrapper too
            env = _command_name(tokens[0]) == "env"
            inner = _shell.unwrap_shell_command(tokens) if env else None
            if inner is None:
                break
            try:
                tokens = _shell.real_invocation_tokens(shlex.split(inner)) or tokens[:1]
            except ValueError:
                break
        name = _command_name(tokens[0])
        if name in _SHELL_INTERPRETERS:
            starts = any(map(_SHELL_C_FLAG.fullmatch, tokens))
            starts = starts or (words.piped and _reads_commands(tokens[1:]))
        else:
            starts = name in _POWERSHELL_HOSTS | {"cmd", "wsl", "eval"}
        if starts or words.broken:
            nested = Statement(tokens)
            nested.piped, nested.broken = words.piped, words.broken
            yield nested


def _add_variable_arguments(command: str, analysis: ShellAnalysis) -> None:
    commands, reasons = variable_arguments(command)
    analysis.commands.extend(commands)
    analysis.unanalysable.extend(reasons)


def _behind_bash_keywords(tokens: list[str]) -> list[list[str]]:
    """Return the command behind ``do``, ``then`` ...; nothing for one like ``bash -n x``."""
    start = 0
    while start < len(tokens) - 1 and tokens[start] in COMMAND_KEYWORDS:
        start += 2 if tokens[start : start + 2] == ["time", "-p"] else 1
    command = tokens[start:]  # nothing is behind a bare ``time -p``
    runs = start and command and not RUNS_NOTHING.match(" ".join(command))
    return [command] if runs else []


def _findings(analysis: ShellAnalysis) -> int:
    return len(analysis.commands) + len(analysis.unanalysable) + len(analysis.disk_destruction)


def _cmd_statement(tokens: list[str]) -> list[str]:
    """Read a cmd statement as its command: drop a ``for`` loop's ``do``, split ``rd/s/q``."""
    if len(tokens) > 1 and tokens[0].lower() == "do":
        tokens = tokens[1:]
    glued = _CMD_GLUED_SWITCHES.match(tokens[0])
    if glued is not None:
        tokens = [glued.group("verb"), glued.group("switches"), *tokens[1:]]
    if tokens[0].lower() in _CMD_REMOVE_VERBS:
        tokens = [_DOUBLED_SWITCH.sub(r"\1", token) for token in tokens]
    return ["cd", tokens[0]] if _DRIVE_SWITCH.match(tokens[0]) and len(tokens) == 1 else tokens


def _cmd_readings(tokens: list[str], analysis: ShellAnalysis) -> list[list[str]]:
    """Return a cmd statement, and what runs behind its ``@``, ``call``, ``else`` and ``if``."""
    readings = [_cmd_statement(tokens)]
    starts = [0]
    for step, start in enumerate(starts):  # grows while it is read
        if len(starts) > _MOST_CMD_CONDITIONS:
            analysis.unanalysable.append("a cmd command has too many conditions")
            break
        word = tokens[start].lower() if start < len(tokens) else ""
        index = start + 1
        if word.startswith("@") and word != "@":
            tokens = [*tokens[:start], tokens[start].lstrip("@"), *tokens[index:]]
            index = start
        elif word == "if":
            while index < len(tokens) and tokens[index].lower() in ("/i", "not"):
                index += 1
            condition, operator = ([t.lower() for t in tokens[index : index + 2]] + ["", ""])[:2]
            if operator in _CMD_COMPARISONS:
                index += 3
            elif condition in ("exist", "errorlevel", "defined", "cmdextversion"):
                index += 2
            else:
                index += 2 if operator.startswith("==") else 1
                if condition.endswith("=="):  # ``a== b``, or ``a==""`` without its quotes
                    starts.append(index + 1)
        elif word not in ("@", "call", "else", "do"):
            if step and start < len(tokens):
                readings.append(_cmd_statement(tokens[start:]))
            continue
        starts.append(index)
    return readings


def _remember_literals(tokens: list[str], analysis: ShellAnalysis) -> None:
    """Record what a Bash statement sets, e.g. ``R=D:/repo``, also in front of a command."""
    if tokens[0] == "for" and len(tokens) > 1:
        tokens = ["", f"{tokens[1]}=$"]  # not read here
    for token in tokens[tokens[0] in ("", "export", "local", "readonly") :]:
        if _ASSIGNMENT.match(token) is None:
            break
        name, value = token.split("=", 1)
        values = analysis.literals.setdefault(name, [])
        found = value if _LITERAL_VALUE.match(value) else None
        if len(values) <= _MOST_VALUES and found not in values:
            values.append(found)
            analysis.read.clear()


def _with_literal_head(
    tokens: list[str], analysis: ShellAnalysis, literals: _PowerShellLiterals | None
) -> list[list[str]]:
    """Expand a leading ``$NAME`` / ``${NAME}`` to each literal that the same command gives it."""
    match = _VARIABLE_HEAD.match(tokens[0])
    if match is None:
        return []
    name, rest = match["braced"] or match["plain"], tokens[0][match.end() :]
    if literals is not None:
        value = literals.get(name.lower())
        if not isinstance(value, str) or not analysis.may_repeat(value):
            return []
        return [[value + rest, *tokens[1:]]]
    values = analysis.literals.get(name, [])
    if len(values) > _MOST_VALUES:
        analysis.unanalysable.append(f"{tokens[0]} has too many different values")
    readings: list[list[str]] = []
    for value in values:
        if value is not None and analysis.may_repeat([value, *tokens]):
            readings.append([value + rest, *tokens[1:]])
            if not rest and len(words := value.split()) > 1:  # Bash splits it, unless quoted
                readings.append([*words, *tokens[1:]])
    return readings


def _variable_texts(
    token: str,
    analysis: ShellAnalysis,
    literals: _PowerShellLiterals | None,
    *,
    for_powershell: bool = False,
) -> list[str]:
    """Return the values of a variable that is a whole command; ask when they are not known.

    :param for_powershell: PowerShell reads the text, and may be what expands it.
    """
    match = _VARIABLE_HEAD.fullmatch(token)
    name = (match["braced"] or match["plain"]) if match else ""
    if not name or (for_powershell and name.lower() in _POWERSHELL_OWN):
        return []
    if literals is None:
        values = analysis.literals.get(name, [None])
        known = [value for value in values if value is not None]
        sure = len(known) == len(values) <= _MOST_VALUES and not analysis.other_writer
    else:
        value = literals.get(name.lower(), ())
        known = [value if isinstance(value, str) else " ".join(value)] if value else []
        sure = bool(known)
    reason = f"the command in {token} cannot be checked"
    if not sure and reason not in analysis.unanalysable:
        analysis.unanalysable.append(reason)
    return known


def _without_cast(tokens: list[str]) -> list[str]:
    """Drop the type in front of a PowerShell variable: ``[int]$n = 5`` reads as ``$n = 5``."""
    cast = _POWERSHELL_CAST.match(tokens[0])
    if cast is None:
        return tokens
    rest = tokens[0][cast.end() :]
    bare = [rest, *tokens[1:]] if rest else tokens[1:]
    return bare if bare and bare[0].startswith("$") else tokens


def _powershell_assigned_value(tokens: list[str]) -> list[str] | None:
    """Return the value tokens of a PowerShell ``$x = ...`` statement, or ``None``."""
    start = 0
    while start < len(tokens) - 1 and tokens[start].endswith(","):  # ``$a, $b = ...``
        start += 1
    tokens = tokens[start:]
    head = tokens[0]
    if "=" in head:
        value = head.split("=", 1)[1]
        return ([value] if value else []) + tokens[1:]
    if len(tokens) > 1 and (operator := _POWERSHELL_ASSIGNMENT.match(tokens[1])):
        value = tokens[1][operator.end() :]
        return ([value] if value else []) + tokens[2:]
    return None


def _leading_list(tokens: list[str]) -> list[str]:
    """Return the tokens of the comma list a statement starts with, e.g. of ``'a', 'b'``."""
    end = 1
    while end < len(tokens) and (tokens[end - 1].endswith(",") or tokens[end].startswith(",")):
        end += 1
    return tokens[:end]


def _check_function_drive(
    tokens: list[str], analysis: ShellAnalysis, literals: _PowerShellLiterals
) -> None:
    """Report a ``function:`` path that an item command gets, or that is kept as a value.

    The drive hands out script blocks such as ``cd..`` under any other name. A path in another
    command's arguments, e.g. a search pattern, is only text.
    A path computed from strings (``'function:'+'cd..'``) is not recognised.
    """
    if tokens[0] in (".", "&") and len(tokens) > 1:
        tokens = tokens[1:]
    tokens = next(iter(_with_literal_head(tokens, analysis, literals)), tokens)
    name = _command_name(tokens[0]).lstrip(".")
    value = _powershell_assigned_value(tokens)
    if name in _REMOVE_VERBS | _CD_VERBS or _ITEM_VERB.fullmatch(name):
        paths = tokens[1:]
    elif value is not None:
        paths = _leading_list(value)
    elif len(tokens) > 1 and tokens[1].lower() == "in":  # ``foreach ($path in ...)``
        paths = _leading_list(tokens[2:])
    else:
        paths = _leading_list(tokens)
    if any(map(_FUNCTION_PATH.search, paths)) or any(map(_FUNCTION_VARIABLE.search, tokens)):
        analysis.unanalysable.append(
            "the function: drive hands out script blocks (such as cd) that cannot be checked"
        )


def _alias_target(arguments: list[str]) -> str | None:
    """Return the command that ``Set-Alias`` / ``New-Alias`` arguments give a new name."""
    positional: list[str] = []
    name_bound = False
    index = 0
    while index < len(arguments):
        token = arguments[index]
        index += 1
        if not token.startswith("-"):
            positional.append(token)
            continue
        parameter, colon, value = token[1:].lower().partition(":")
        if any(switch.startswith(parameter) for switch in _ALIAS_SWITCHES):
            continue
        if not colon:
            value = arguments[index] if index < len(arguments) else ""
            index += 1
        if "value".startswith(parameter):
            return value
        name_bound = name_bound or "name".startswith(parameter)
    remaining = positional if name_bound else positional[1:]
    return remaining[0] if remaining else None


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


def _check_git_alias(tokens: list[str], analysis: ShellAnalysis) -> None:
    """Report a git command that gives itself an alias, which can stand for any command.

    ``git -c alias.p=push p -f`` is a forced push. An alias in a configuration file is not seen.
    """
    from omnigent.policies.builtins import _shell, github

    command = _shell.real_invocation_tokens(tokens)
    if command[:1] and _command_name(command[0]) == "env":
        with contextlib.suppress(ValueError):
            split = shlex.split(_shell.unwrap_shell_command(["env", *command[1:]]) or "")
            tokens = [*tokens[: len(tokens) - len(command)], *split]
        command = _shell.real_invocation_tokens(tokens)
    if not command or _command_name(command[0]) != "git":
        return
    found = any(map(_ALIAS_ASSIGNMENT.match, tokens[: len(tokens) - len(command)]))
    words = iter(command[1:])
    for word in words:
        if not word.startswith("-"):
            break
        option, _, value = word.partition("=")
        if word in github._GIT_GLOBAL_VALUE_OPTS:
            value = next(words, "")
        found |= option in ("-c", "--config-env") and value.lower().startswith("alias.")
    reason = "git gets an alias on the command line, which can stand for any command"
    if found and reason not in analysis.unanalysable:
        analysis.unanalysable.append(reason)


def _map_statement(
    tokens: list[str],
    analysis: ShellAnalysis,
    depth: int,
    emit_all: bool,
    *,
    literals: _PowerShellLiterals | None = None,
) -> None:
    powershell = literals is not None
    if literals is not None:
        _check_function_drive(tokens, analysis, literals)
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
        # Dot-sourcing and the call operator run the command that follows, as in ``foo & . git``.
        last = len(tokens) - 1
        tokens = tokens[next((i for i, t in enumerate(tokens) if t not in (".", "&")), last) :]
    elif powershell and re.match(r"^\.[^\\/.]", tokens[0]):
        # ``."git" push`` dot-sources the quoted name; ``.\x.ps1`` stays a path.
        invoked = True
        tokens = [tokens[0][1:], *tokens[1:]]
    if powershell and not invoked:
        tokens = _without_cast(tokens)
    if powershell and not invoked and tokens[0].startswith("$"):
        # A PowerShell statement that starts with a variable is an expression, not a
        # command; only an assignment's value can run one (``$x = Remove-Item ...``).
        value = _powershell_assigned_value(tokens)
        if value:  # strictly shorter than the statement, so this recursion ends
            _map_statement(value, analysis, depth, emit_all, literals=literals)
        return
    if readings := _with_literal_head(tokens, analysis, literals):
        # ``G=git; $G push`` reads as ``$G push`` to the upstream policies, so emit it.
        for reading in readings:
            _map_statement(reading, analysis, depth, True, literals=literals)
        return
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
        arguments = _expand_arguments(name, arguments, literals, analysis)
    if powershell and name in _ALIAS_VERBS and (alias_of := _alias_target(arguments)):
        if "$" in alias_of:
            analysis.unanalysable.append(f"{name} names a command that cannot be checked")
        elif _DRIVE_SWITCH.match(alias_of):
            _map_statement(["cd", alias_of], analysis, depth, emit_all, literals=literals)
        elif _CD_GLUED.match(alias_of) or _command_name(alias_of) in _CD_VERBS | _POP_VERBS:
            _map_statement([alias_of], analysis, depth, emit_all, literals=literals)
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
        _map_cmd(arguments, analysis, depth, literals)
    elif name in _POWERSHELL_HOSTS:
        _map_powershell_host(arguments, analysis, depth, literals)
    elif name == "wsl":
        _map_wsl(arguments, analysis, depth)
    elif name in _SHELL_INTERPRETERS:
        _map_shell_interpreter(name, arguments, analysis, depth, literals)
    else:
        converted = _convert_git_paths(arguments, analysis) if name == "git" else arguments
        translated = name != tokens[0] or converted != arguments
        if (emit_all or translated) and not (analysis.skip_path_heads and has_path_head):
            analysis.commands.append(shlex.join([name, *converted]))
        _map_indirect_delete(name, arguments, analysis, depth)
        if name == "eval" and not powershell and arguments:
            inner_text = " ".join(arguments)
            _analyze_text(inner_text, _POWERSHELL_ESCAPE, analysis, depth + 1, emit_all=False)
            for text in _unread(
                _variable_texts(inner_text, analysis, literals), name, analysis, depth
            ):
                _emit_posix_command(text, analysis, depth + 1)


def _expand_arguments(
    name: str, arguments: list[str], literals: _PowerShellLiterals, analysis: ShellAnalysis
) -> list[str]:
    """Write out ``@name``, and for ``git``, ``gh`` and ``glab`` also ``$name``.

    PowerShell gives such a program one argument per element of the array ``$name`` holds.
    """
    expanded: list[str] = []
    unknown: list[str] = []
    as_text = False
    for argument in arguments:
        variable = None if name in _REMOVE_VERBS else _VARIABLE_HEAD.fullmatch(argument)
        if isinstance(argument, _Splat) or variable:
            key = (variable["braced"] or variable["plain"]) if variable else argument[1:]
            value = literals.get(key.lower())
            if value is not None and analysis.may_repeat(value):
                expanded.extend((value,) if isinstance(value, str) else value)
                as_text = as_text or variable is not None
                continue
        if variable and expanded[-1:] not in _DATA_OPTIONS:
            unknown.append(argument)
        if isinstance(argument, (_Splat, _ComputedArgument)):
            analysis.unanalysable.append(f"{name} gets arguments from {argument}")
        expanded.append(argument)
    if as_text:  # ``'$name'`` is not a variable
        analysis.commands.append(shlex.join([name, *arguments]))
    if unknown and unknown_command(name, expanded):
        analysis.unanalysable.append(f"{name} gets arguments from {unknown[0]}")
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
            if depth < _MAX_NESTING and analysis.may_repeat(clause):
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
            if match and not analysis.may_repeat(value):
                value = target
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
        unknown = set(variables)
        targets = [t for t in targets if t not in unknown]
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


def _unread(texts: list[str], shell: str, analysis: ShellAnalysis, depth: int) -> list[str]:
    """Return the texts that were not read as *shell* reads them, so that each is read once."""
    unread: list[str] = []
    for text in texts:
        way = (shell, depth, analysis.exact, analysis.other_writer, analysis.embedded, text)
        if way in analysis.read:
            analysis.commands.append(":")  # so that a pipe into it is no pipe into a bare shell
        elif analysis.may_repeat(text):  # a value that is set in between makes it unread
            analysis.read.add(way)
            unread.append(text)
    return unread


def _command_texts(
    tokens: list[str],
    shell: str,
    analysis: ShellAnalysis,
    depth: int,
    literals: _PowerShellLiterals | None,
) -> list[str]:
    """Rebuild a command line from tokens; a single token is a full command, or a variable's."""
    if len(tokens) > 1:
        quoted = subprocess.list2cmdline(tokens)
        # PowerShell runs the words joined with spaces; the quoted text only adds questions.
        joined = [" ".join(tokens)] if shell == "pwsh" else []
        return list(dict.fromkeys([*joined, quoted]))
    values = _variable_texts(tokens[0], analysis, literals, for_powershell=shell == "pwsh")
    if not values:
        return [tokens[0]]
    # PowerShell writes out a value it knows, so no shell reads the variable itself.
    texts = values if literals is not None else [tokens[0], *values]
    return _unread(texts, shell, analysis, depth)


def _map_cmd(
    arguments: list[str],
    analysis: ShellAnalysis,
    depth: int,
    literals: _PowerShellLiterals | None,
) -> None:
    doubled = False
    for index, token in enumerate(arguments):
        flag = _CMD_RUN_FLAG.match(token)
        if flag and not (doubled and token.startswith("//")):
            glued = token[flag.end() :]
            inner = ([glued] if glued else []) + arguments[index + 1 :]
            for text in _command_texts(inner, "cmd", analysis, depth, literals) if inner else ():
                _analyze_text(text, _CMD_ESCAPE, analysis, depth + 1)
            if not token.startswith("//"):
                return
            doubled = True  # a ``/c`` behind it is read as well


def _powershell_flag(token: str) -> str | None:
    """Return the lowercase body of a ``-flag`` / ``/flag`` token, or ``None``."""
    if len(token) > 1 and token[0] in "-/" and token[1].isalpha():
        return token[1:].lower()
    return None


def _map_powershell_host(
    arguments: list[str],
    analysis: ShellAnalysis,
    depth: int,
    literals: _PowerShellLiterals | None,
) -> None:
    index = 0
    while index < len(arguments):
        body = _powershell_flag(arguments[index])
        index += 1
        if body is None:
            inner = arguments[index - 1 :]
            for text in _command_texts(inner, "pwsh", analysis, depth, literals):
                _analyze_text(text, _POWERSHELL_ESCAPE, analysis, depth + 1)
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
                for text in _command_texts(inner, "pwsh", analysis, depth, literals):
                    _analyze_text(text, _POWERSHELL_ESCAPE, analysis, depth + 1)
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
    if _CMD_ESCAPE in decoded:  # cmd text loses it below, and a policy may look for it
        analysis.commands.append(decoded)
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
        command = inner[0] if len(inner) == 1 else shlex.join(inner)
        _add_variable_arguments(" ".join(inner), analysis)  # a Linux shell expands them again
        _emit_posix_command(command, analysis, depth + 1)


def _map_shell_interpreter(
    name: str,
    arguments: list[str],
    analysis: ShellAnalysis,
    depth: int,
    literals: _PowerShellLiterals | None,
) -> None:
    # Local import: the upstream module is patched by this fork's registry.
    from omnigent.policies.builtins.orchestration import _interpreter_command_string

    split: list[str] = []
    for argument in arguments:
        named = _SHELL_NAMED_OPTION.fullmatch(argument)
        split += [named[1] + named[2], named[1] + named[3]] if named else [argument]
    parsed = _interpreter_command_string([name, *split])
    body, syntax_only = parsed if parsed is not None else (None, False)
    if body is not None and not syntax_only:  # else a script operand or ``-n``: nothing runs
        for index, token in enumerate(arguments[:-1]):
            if _SHELL_C_FLAG.fullmatch(token):
                inner = arguments[index + 1] if split == arguments else body
                for text in _command_texts([inner], "sh", analysis, depth, literals):
                    _add_variable_arguments(text, analysis)
                    _emit_posix_command(text, analysis, depth + 1)
                if split == arguments:
                    return
                break  # GitLab's policy asks about a ``-euo`` in the command itself
    analysis.commands.append(shlex.join([name, *arguments]))


def _emit_posix_command(command: str, analysis: ShellAnalysis, depth: int) -> None:
    """Keep a POSIX inner command verbatim and also scan it for Windows forms."""
    analysis.commands.append(command)
    _analyze_text(command, _POWERSHELL_ESCAPE, analysis, depth, emit_all=False)
