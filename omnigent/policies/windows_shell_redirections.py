"""Read statements without their redirections, which hide the command a nested shell gets.

``pwsh -c "git push" 2>&1`` gives ``pwsh`` one text, but a splitter that keeps ``2>`` as a word
sees two, and takes the first for a string. :func:`bash_statements` returns the words Bash passes
on; :func:`without_redirections` does the same for PowerShell and cmd text, which
:mod:`omnigent.policies.windows_shell` then splits. Both add a reading, and replace none.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from omnigent.policies.shell_heredoc import Heredoc, skip_heredoc_bodies
from omnigent.policies.windows_shell_text import closing_bracket, expandable_string
from omnigent.policies.windows_shell_variables import COMMAND_KEYWORDS

_BASH = re.compile(
    r"(?P<joined>\\\n)"
    r"|\\(?P<escaped>[\s\S])"
    r"|\$?'(?P<single>(?:(?<=\$')(?:\\[\s\S]|[^'\\])*+|[^']*+))(?:'|\Z)"
    r"|(?P<double>\$?\")"
    r"|(?P<open>\$\(|[<>]\()"
    r"|(?P<tick>`)"
    r"|(?P<space>[^\S\n]+)"
    r"|(?P<redirection>&>>?|<<<|<<-?|>>|>\||[<>]&|<>|[<>])"
    r"|(?P<group>\()|(?P<close>\))"
    r"|(?P<end>[;&|\n])"
    r"|(?P<plain>[^\s\\'\"`$<>;&|()#]++|[\s\S])"
)
_BASH_STRING = re.compile(
    r"(?P<joined>\\\n)|\\(?P<escaped>[$`\"\\])|(?P<double>\")|(?P<open>\$\()|(?P<tick>`)"
    r"|(?P<plain>[^\\\"$`]++|[\s\S])"
)
_CONDITION = re.compile(r"\b(?:(?:else)?if|while|until|switch)[ \t]*\Z", re.I)
_DESCRIPTOR = re.compile(r"\d+|\{\w+\}")
# Words that a command follows; ``time`` is a wrapper with options.
_LEADING_WORDS = COMMAND_KEYWORDS - {"time"} | {"}"}
_DEEPEST = 4

_REDIRECTION = r"(?:(?<![^\s;|&(){}])[*\d])?(?:>>?(?:&\d)?|<)[ \t]*"
_POWERSHELL = re.compile(
    rf"(?P<redirection>{_REDIRECTION})|(?P<group>\$?\()|(?P<double>\")"
    r"|(?P<end>[\s;|&){}])"
    r"|'(?:[^']|'')*+(?:'|\Z)|`[\s\S]|\$\{[^}\n]{0,500}+\}|[^\s;|&(){}'\"`$<>*\d]++|[\s\S]"
)
_CMD = re.compile(
    rf"(?P<redirection>{_REDIRECTION})|(?P<group>(?!))|(?P<double>(?!))|(?P<end>[\s;|&()])"
    r"|\"[^\"]*+(?:\"|\Z)|\^[\s\S]|[^\s;|&()\"^<>\d]++|[\s\S]"
)


class Statement(list[str]):
    """The words of one statement."""

    piped = False  # it reads the output of a ``|``
    broken = False  # a redirection stands before its last word
    # It is part of ``((...))``, ``x=(...)``, a ``case`` pattern or PowerShell's ``if (...)``.
    value = False


@dataclass
class _Frame:
    """The statement being read, one per open ``$(``, backtick or ``(``."""

    opened: str = ""
    start: int = 0
    words: list[str] = field(default_factory=list)
    word: list[str] | None = None
    quoted: bool = False  # the word has a quoted part, so it is no keyword or descriptor
    double: bool = False  # inside ``"``
    target: bool = False  # the next word is the target of a redirection
    leading: bool = True  # a keyword may stand here
    cases: int = 0  # open ``case`` commands, whose patterns end in ``)``
    piped: bool = False  # the next statement reads the output of a ``|``
    redirected: bool = False  # the statement has a redirection
    broken: bool = False  # see :class:`Statement`
    inner: bool = False  # inside a substitution
    value: bool = False  # see :class:`Statement`


def bash_statements(text: str, embedded: list[str] | None = None) -> list[Statement]:
    """Return the words of every statement in Bash *text*, also of those in a substitution.

    Redirections with their targets, comments, here-document bodies and the reserved words
    before a command are left out. Quotes are removed; variables stay as they are written.

    :param embedded: Receives the text of each outermost substitution but a quoted ``$(...)``,
        which :mod:`omnigent.policies.windows_shell` finds itself.
    """
    from omnigent.policies.builtins._shell import HEREDOC_DELIMITER

    statements: list[Statement] = []
    frame = _Frame()
    outer: list[_Frame] = []
    heredocs: list[Heredoc] = []
    unclosed = False

    def add(piece: str) -> None:
        frame.word = [] if frame.word is None else frame.word
        frame.word.append(piece)

    def end_statement(*, value: bool = False) -> None:
        if frame.words:
            statement = Statement(frame.words)
            statement.piped, statement.value = frame.piped, value or frame.value
            statement.broken = frame.broken
            statements.append(statement)
            frame.piped = False
        frame.redirected = frame.broken = False
        frame.words, frame.target, frame.leading = [], False, True

    def end_word() -> None:
        if frame.word is None:
            return
        word, plain = "".join(frame.word), not frame.quoted
        frame.word, frame.quoted = None, False
        if frame.target:
            frame.target = False
        elif plain and word == "{":
            end_statement()
        elif not (plain and frame.leading and word in _LEADING_WORDS):
            if plain and frame.leading and word in ("case", "esac"):
                frame.cases = max(0, frame.cases + (1 if word == "case" else -1))
            frame.leading = plain and frame.leading and word in ("time", "esac")
            frame.words.append(word)
            frame.broken = frame.redirected

    def end_substitution(end: int) -> None:
        nonlocal frame
        end_word()
        end_statement()
        closed, frame = frame, outer.pop()
        if closed.opened != "(":  # the raw text, unless every level would repeat it
            add(text[closed.start : end] if len(outer) < _DEEPEST else "$(...)")
            if embedded is not None and not frame.inner:
                if closed.opened != "$(" or not frame.double:
                    embedded.append(
                        text[closed.start + len(closed.opened) : end].removesuffix(
                            "`" if closed.opened == "`" else ")"
                        )
                    )

    index = 0
    while index < len(text):
        token = (_BASH_STRING if frame.double else _BASH).match(text, index)
        assert token is not None  # the last alternative matches any character
        kind, start, index = token.lastgroup, index, token.end()
        if kind == "joined":
            continue
        if kind == "tick" and frame.opened == "`":
            end_substitution(index)
        elif kind in ("open", "tick", "group"):
            value = False
            if kind == "group":
                end_word()
                pattern = frame.words[:1] == ["case"] and frame.words[-1] == "in"
                value = (
                    frame.value
                    or pattern
                    or text[start - 1 : start] in ("(", "=")
                    or _CONDITION.search(text, max(0, start - 20), start) is not None
                )
                end_statement()
            outer.append(frame)
            piped, inner = frame.piped, frame.inner
            frame = _Frame(token[0], start, piped=piped, inner=inner, value=value)
            if kind != "group":
                frame.piped, frame.inner = False, True
        elif kind == "double":
            frame.double = not frame.double
            frame.quoted = True
            add("")
        elif kind in ("single", "escaped"):
            frame.quoted = True
            add(token[kind])
        elif kind == "plain":
            if token[0] == "#" and frame.word is None and not frame.double:
                newline = text.find("\n", index)
                index = len(text) if newline < 0 else newline
            else:
                add(token[0])
        elif kind == "redirection":
            word = "" if frame.word is None or frame.quoted else "".join(frame.word)
            if token[0][0] != "&" and _DESCRIPTOR.fullmatch(word):
                frame.word = None
            end_word()
            frame.redirected = True
            heredoc = HEREDOC_DELIMITER.match(text, start)
            if heredoc is None:
                frame.target = True
            else:
                name = heredoc["delimiter"]
                quoted = name[0] in "'\""
                name = name[1:-1] if quoted else name
                heredocs.append(Heredoc(name, bool(heredoc["tabs"]), quoted, None))
                index = heredoc.end()
        else:  # a space, a separator or ``)``
            end_word()
            if kind == "space":
                continue
            if kind == "close" and not frame.cases and frame.opened not in ("", "`"):
                end_substitution(index)
                continue
            end_statement(value=kind == "close")
            if token[0] == "|":
                frame.piped = "|" not in (text[start - 1 : start], text[index : index + 1])
            if token[0] == "\n" and heredocs and not unclosed:
                skipped = skip_heredoc_bodies(text, index, heredocs)
                heredocs = []
                if skipped is not None:
                    index = skipped[0]
                else:  # read the body too, and look for no other one
                    unclosed = True
    while outer:  # what is not closed is read too
        end_substitution(len(text))
    end_word()
    end_statement()
    return statements


def without_redirections(text: str, *, powershell: bool, depth: int = 0) -> str:
    """Return PowerShell or cmd *text* without redirections and their targets.

    What a target such as ``> (Join-Path $a b)`` runs follows on a line of its own.
    """
    pattern = _POWERSHELL if powershell else _CMD
    kept: list[str] = []
    targets: list[str] = []
    in_target = False
    index = 0
    while index < len(text):
        token = pattern.match(text, index)
        assert token is not None  # the last alternative matches any character
        start, index = index, token.end()
        if token["redirection"]:
            kept.append(" ")
            in_target = "&" not in token[0]
            continue
        if token["double"]:
            index = expandable_string(text, index)[1]
        elif token["group"] and in_target:
            index = closing_bracket(text, index - 1) + 1
            targets.append(text[start:index])
        in_target = in_target and not token["end"]
        if not in_target:
            kept.append(text[start:index])
    if depth < _DEEPEST:
        for target in targets:
            kept.append(
                "\n" + without_redirections(target, powershell=powershell, depth=depth + 1)
            )
    return "".join(kept)
