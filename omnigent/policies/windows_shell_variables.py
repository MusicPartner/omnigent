"""What the variables in the arguments of ``git``, ``gh`` and ``rg`` hold in a Bash command.

An unquoted ``$name`` can be an option (``f=-XDELETE; gh api repos/o/r $f``), which no policy
sees. :func:`variable_arguments` spells such commands with the values the same command gives the
variable. It reports a variable whose value it does not know only where an option could change
what is written: a whole word of ``gh api`` or of a command the GitHub policy lists as a write.
"""

from __future__ import annotations

import bisect
import itertools
import re
import shlex
from collections.abc import Iterator
from typing import NamedTuple

_PROGRAM = re.compile(r"(?:.*[\\/])?(?P<name>git|gh|rg)(?:\.exe)?", re.I | re.S)
_REFERENCE = r"\$(?:(?P<plain>[A-Za-z_]\w*)|\{(?P<braced>\w+)\}|\{(?!#)[^}]*+(?:\}|\Z)|[@*0-9])"
# Each element of ``"${name[@]}"`` or ``"$@"`` is a word of its own, also in quotes.
_ELEMENTS = r"(?P<open>\"?)\$(?:\{(?P<array>\w+)\[[@*]\]\}|@)(?P=open)"
_PIECE = re.compile(
    rf"'[^']*'|\\.|{_ELEMENTS}|(?P<double>\"(?:\\.|[^\"\\])*\")|{_REFERENCE}", re.S
)
_ARRAY = re.compile(
    r"(?<![\w$])(?P<name>[A-Za-z_]\w*)(?P<adds>\+?)=\((?P<words>(?:'[^']*+'"
    r"|\"(?:\\.|[^\"\\])*+\"|\\.|\$\([^()]*+\)|[^'\"\\()#]|(?<!\s)#)*+)\)",
    re.S,
)
_IN_DOUBLE = re.compile(rf"\\.|{_REFERENCE}", re.S)
_WORD = re.compile(r"(?:'[^']*'|\"(?:\\.|[^\"\\])*\"|\\.|\$\{[^}]*+(?:\}|\Z)|[^\s'\"\\])+", re.S)
_ASSIGNMENT = re.compile(r"(?P<name>[A-Za-z_]\w*)=(?P<value>.*)", re.S)
_REDIRECTION = re.compile(r"[\d&]*[<>]+[&|]?")
# Bash words that a command follows.
COMMAND_KEYWORDS = frozenset(
    {"if", "then", "elif", "else", "while", "until", "do", "!", "time", "coproc"}
)
_KEYWORDS = COMMAND_KEYWORDS | {"for", "fi", "done"}
# Reserved words that a command follows: ``do git push`` runs ``git push``. ``time`` is a
# wrapper to the splitter, except in ``time ! git push``.
_RESERVED_WORDS = re.compile(
    r"\A(?:(?:do|then|else|elif|if|while|until|coproc|!|time(?=\s+!))\s+)+"
)
# ``bash -n FILE`` and a ``find`` without an action run nothing, but the policies ask about them.
RUNS_NOTHING = re.compile(
    r"(?:ba|z|da|k)?sh\s+-n\s+[^-+\s]|find\s(?!.*-(?:exec|ok|delete|f))", re.S
)
_ASSIGNING_COMMANDS = frozenset({"export", "local", "readonly"})
# Commands and forms that set a variable without an assignment this module reads.
OTHER_WRITER = re.compile(
    r"(?<![\w./-])(?:read|mapfile|readarray|getopts|eval|source|let|unset|case|select|declare"
    r"|typeset)(?![\w-])|(?:^|[;&|\n])[ \t]*\.\s|printf\s+-v|\(\(|\bIFS=|\$\{\w+:?=|\w\+=|\w\]="
)
_OPERATOR_BEHIND = re.compile(r"[ \t]*([;|&(]{0,2})")
_SET_IN_UNREAD = re.compile(r"\b([A-Za-z_]\w*)=|\bfor\s+([A-Za-z_]\w*)")
_NUMBERS = re.compile(r"\{\d+\.\.\d+\}")
_BRACE_LIST = re.compile(r"\{.*(?:,|\.\.)", re.S)
_FILE_PATTERN = re.compile(r"[*?\[]")
# Paths, unless the command sets them itself.
_PATHS = frozenset({"HOME", "PWD"})
_MOST_SPELLINGS = 50  # of one command
_MOST_COMMANDS = 200
_LONGEST_VALUE = 1000
_LONGEST_COMMAND = 20_000
_MOST_PASSES = 4


class _Reference(NamedTuple):
    start: int
    end: int
    name: str | None  # ``None`` for ``$1``, ``$@`` or ``${name%x}``
    quoted: bool


def _references(text: str) -> Iterator[_Reference]:
    for piece in _PIECE.finditer(text):
        if piece["open"] is not None:
            name = f"{piece['array']}[@]" if piece["array"] else None
            yield _Reference(*piece.span(), name, False)
        elif piece["double"] is not None:
            for inner in _IN_DOUBLE.finditer(text, piece.start() + 1, piece.end() - 1):
                if inner[0].startswith("$"):
                    name = inner["plain"] or inner["braced"]
                    yield _Reference(inner.start(), inner.end(), name, True)
        elif piece[0].startswith("$"):
            yield _Reference(*piece.span(), piece["plain"] or piece["braced"], False)


def _arrays(command: str) -> dict[str, set[str]]:
    """Return what *command* gives each array, as it is written there, by ``name[@]``."""
    arrays: dict[str, set[str]] = {}
    for array in _ARRAY.finditer(command) if len(command) <= _LONGEST_COMMAND else ():
        name, words = f"{array['name']}[@]", array["words"].replace("\n", " ")
        texts = arrays.get(name, set())
        if array["adds"]:  # maybe in a branch only, but it counts
            texts = {f"{text} {words}" for text in texts or {""}}
        arrays[name] = texts | (set() if array["adds"] else {words})
        if len(arrays[name]) > _MOST_SPELLINGS or max(map(len, arrays[name])) > _LONGEST_VALUE:
            return {}
    return arrays


def _spellings(text: str, values: dict[str, set[str]], *, split: bool) -> list[str] | None:
    """Return *text* with each known variable written out, or ``None`` when there are too many.

    :param split: Bash splits an unquoted value into words here; in an assignment it does not.
    """
    known = [reference for reference in _references(text) if reference.name in values]
    names = sorted({str(reference.name) for reference in known})
    spelled: list[str] = []
    for choice in itertools.product(*(sorted(values[name]) for name in names)):
        if len(spelled) == _MOST_SPELLINGS:
            return None
        value_of = dict(zip(names, choice, strict=True))
        result = text
        for reference in reversed(known):
            value = value_of[str(reference.name)]
            if str(reference.name).endswith("]"):
                pass  # an array keeps its own quotes
            elif reference.quoted:
                value = re.sub(r'(["\\$`])', r"\\\1", value)
            else:
                value = " ".join(map(shlex.quote, value.split() if split else [value]))
            result = result[: reference.start] + value + result[reference.end :]
        spelled.append(result)
    return spelled


class _Variables:
    """The values that a command's own text gives its variables."""

    def __init__(self, command: str) -> None:
        self.arrays = _arrays(command)
        self.values: dict[str, set[str] | None] = {}  # all of them; ``None``: not known
        self.restart()

    def restart(self) -> None:
        self.readable = True
        self.blocks: list[set[str]] = [set()]  # per open block, what was surely set
        self.chain: set[str] = set()  # what was set if this ``&&`` chain still runs

    def open(self) -> None:
        self.blocks.append(set(self.blocks[-1]))

    def close(self) -> None:
        if len(self.blocks) > 1:
            self.blocks.pop()

    def known(self, text: str) -> dict[str, set[str]]:
        """Return the values of the variables that *text* uses, as far as they are certain."""
        found: dict[str, set[str]] = {}
        for reference in _references(text) if self.readable or self.arrays else ():
            name = reference.name
            if name in self.arrays:
                found[name] = self.arrays[name]
            elif self.readable and name and (name in self.blocks[-1] or name in self.chain):
                values = self.values[name]
                if values is not None:
                    found[name] = values
        return found

    def add(self, name: str, words: list[str], *, split: bool = False) -> None:
        """Record what an assignment or a ``for`` list gives *name*."""
        values = self.values.setdefault(name, set())
        for word in words:
            word = _NUMBERS.sub("1", word)
            known = self.known(word)
            literal = all(reference.name in known for reference in _references(word))
            spelled = _spellings(word, known, split=split) if literal else None
            if values is None or spelled is None or _BRACE_LIST.search(_PIECE.sub("", word)):
                self.values[name] = None
                return
            values.update(value for text in spelled for value in shlex.split(text) or [""])
        if values and any(len(v) > _LONGEST_VALUE or _FILE_PATTERN.search(v) for v in values):
            self.values[name] = None


def _with_operators(command: str, segments: list[str]) -> Iterator[tuple[str, str, str]]:
    """Yield each segment with what is before it, and the operator behind it.

    Before it are operators, and any command that the splitter does not read.
    """
    position = 0
    for segment in segments:
        start = command.find(segment, position)
        if start < 0:
            yield command[position:], segment, ""
            continue
        before = command[position:start]
        position = start + len(segment)
        behind = _OPERATOR_BEHIND.match(command, position)
        assert behind is not None  # it matches an empty text too
        yield before.strip(), segment, behind[1]
    yield command[position:], "", ""


def with_reserved_word_commands(segments: list[str]) -> list[str]:
    """Add what runs behind ``do``, ``then`` or ``!`` after its own segment."""
    found: list[str] = []
    for segment in segments:
        found.append(segment)
        command = _RESERVED_WORDS.sub("", segment)
        if command != segment and not RUNS_NOTHING.match(command):
            found.append(command)
    return found


def variable_arguments(command: str) -> tuple[list[str], list[str]]:
    """Judge the variables in the arguments of ``git``, ``gh`` and ``rg``.

    :param command: Text that Bash runs.
    :returns: The commands with the known values written out, and a reason per unknown variable
        that may be an option of a command that writes.
    """
    from omnigent.policies.builtins import _shell  # patched by the fork, so not at import

    if "$" not in command or not re.search(r"\b(?:git|gh|rg)\b", command, re.I):
        return [], []
    try:
        segments = _shell.split_command_segments(command)
    except _shell.UnsupportedShellSyntax as error:
        segments = error.completed_segments
    # The splitter gives ``git push`` again behind ``do git push``.
    segments = [
        segment
        for before, segment in zip(["", *segments], segments, strict=False)
        if before == segment or _RESERVED_WORDS.sub("", before) != segment
    ]
    if sum(map(len, segments)) > _LONGEST_COMMAND:
        return _read_segments(command, segments, None)
    variables = _Variables(command)
    # A loop or a function also runs with what is set further down, so read until no value is new.
    for _ in range(0 if OTHER_WRITER.search(command) else _MOST_PASSES):
        before = {name: values and set(values) for name, values in variables.values.items()}
        found = _read_segments(command, segments, variables)
        if variables.values == before:
            return found
        variables.restart()
    return _read_segments(command, segments, None)


def _read_segments(
    command: str, segments: list[str], variables: _Variables | None
) -> tuple[list[str], list[str]]:
    """Judge each segment; without *variables*, no value is known."""
    commands: list[str] = []
    reasons: list[str] = []
    nothing_known = variables is None
    variables = variables or _Variables(command)
    for before, segment, behind in _with_operators(command, segments):
        if nothing_known or re.search(r"[^\s;|&(){}]", before):
            variables.readable = False
            for name in _SET_IN_UNREAD.finditer(before):
                variables.values[name[1] or name[2]] = None
        for sign in before:
            if sign in "({":
                variables.open()
            elif sign in ")}":
                variables.close()
        if before != "&&":
            variables.chain.clear()
        words = _open_keywords(list(_WORD.finditer(segment)), variables)
        if not words:
            continue
        assigning = words[0][0] in _ASSIGNING_COMMANDS
        assignments = [_ASSIGNMENT.fullmatch(word[0]) for word in words[assigning:]]
        if not all(assignments):
            _judge(segment, words, variables, commands, reasons)
            continue
        for assignment in filter(None, assignments):
            name = assignment["name"]
            # ``x=(a b)`` is an array, which this does not read.
            variables.add(name, ["$@" if behind.startswith("(") else assignment["value"]])
            in_subshell = behind[:1] in ("|", "&") and behind not in ("||", "&&")
            if not before.endswith(("&", "|")) and not in_subshell:
                variables.blocks[-1].add(name)
            elif before.endswith("&&"):
                variables.chain.add(name)
    return commands, reasons


def _open_keywords(words: list[re.Match[str]], variables: _Variables) -> list[re.Match[str]]:
    """Follow the blocks that a segment's first words open and close; return the other words."""
    count = 0
    while count < len(words) and (keyword := words[count][0]) in _KEYWORDS:
        count += 1
        if keyword in ("if", "for", "while", "until"):
            variables.open()
        elif keyword in ("fi", "done"):
            variables.close()
        elif keyword in ("else", "elif"):
            variables.close()
            variables.open()
        if keyword == "for" and words[count:]:
            name = words[count][0]
            variables.add(name, [word[0] for word in words[count + 2 :]] or ["$@"], split=True)
            variables.blocks[-1].add(name)
            return []
    return words[count:]


def _judge(
    segment: str,
    words: list[re.Match[str]],
    variables: _Variables,
    commands: list[str],
    reasons: list[str],
) -> None:
    from omnigent.policies.builtins import _shell

    try:
        tokens = shlex.split(segment[words[0].start() :])
    except ValueError:
        return  # the policies ask about it
    invocation = _shell.real_invocation_tokens(tokens)
    if not invocation:
        return
    inner = _shell.unwrap_shell_command(invocation)
    if inner is not None:
        for found, extra in zip((commands, reasons), variable_arguments(inner), strict=True):
            found.extend(extra)
        return
    known = variables.known(segment)
    head = known.get(invocation[0].strip("${}")) if invocation[0].startswith("$") else None
    program = next(filter(None, map(_PROGRAM.fullmatch, head or {invocation[0]})), None)
    if program is None:
        return
    name = program["name"].lower()
    spelled = _spellings(segment, known, split=True)
    texts = [text[words[0].start() :] for text in spelled or [segment]]
    writes = any(_writes(name, text) for text in texts)
    if spelled is None or len(commands) + len(spelled) > _MOST_COMMANDS:
        if writes or any("$" in word for word in _subcommand(texts[0])[:1]):
            reasons.append(f"{name} runs with too many different values")
    elif spelled != [segment]:
        commands.extend(texts)
    if not writes:
        return
    first = len(tokens) - len(invocation)
    operands = _first_operand(tokens, first)
    ends = [word.end() for word in words]
    for reference in _references(segment):
        text = segment[reference.start : reference.end]
        index = bisect.bisect_right(ends, reference.start)
        if (
            words[index][0] != text  # quoted, or a part of a longer word
            or (reference.name in known and "$" not in str(known[reference.name]))
            or (reference.name in _PATHS and reference.name not in variables.values)
        ):
            continue
        # ``git push > $f`` and what is before the program are no arguments of it.
        redirected = _REDIRECTION.fullmatch(words[index - 1][0])
        if len(tokens) != len(words) or not (index < first or index >= operands or redirected):
            reasons.append(f"{name} gets arguments from an unquoted {text}")


def _subcommand(text: str) -> list[str]:
    """Return the words of a ``git`` or ``gh`` command from its subcommand on."""
    from omnigent.policies.builtins import _shell, github

    words = _shell.real_invocation_tokens(shlex.split(text))[1:]
    while words and words[0].startswith("-"):
        takes_value = words[0] in github._GIT_GLOBAL_VALUE_OPTS or words[0] in ("-R", "--repo")
        words = words[2 if takes_value else 1 :]
    return words


def unknown_command(program: str, arguments: list[str]) -> bool:
    """Whether a variable names the subcommand, or may be the ``-X`` of a ``gh api``."""
    from omnigent.policies.builtins import github

    words = _subcommand(shlex.join([program, *arguments]))
    named = 2 if words and words[0] in github._GH_WRITE_ACTIONS and program == "gh" else 1
    return words[:1] == ["api"] or any(word.startswith("$") for word in words[:named])


def _writes(program: str, text: str) -> bool:
    """Whether the GitHub policy lists the command as a write; ``gh api`` is one with ``-X``."""
    from omnigent.policies.builtins import github

    if program not in ("git", "gh") or not (words := _subcommand(text)):
        return False
    if program == "git":
        return words[0] in github._GIT_WRITE_SUBCMDS
    actions = github._GH_WRITE_ACTIONS.get(words[0], frozenset())
    return words[0] == "api" or not actions.isdisjoint(words[1:2])


def _first_operand(tokens: list[str], first: int) -> int:
    """Return the index behind the ``--`` that ends the options, or the number of tokens."""
    if "--" not in tokens[first + 1 :]:
        return len(tokens)
    end = tokens.index("--", first + 1)
    # ``-p --`` may make ``--`` the value of ``-p``, but not that of ``-1`` or ``--a=b``.
    no_value = re.fullmatch(r"[^-].*|-\d+|--[^=]+=.*", tokens[end - 1], re.S)
    return end + 1 if no_value else len(tokens)
