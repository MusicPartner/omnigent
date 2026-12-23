"""Spell PowerShell text so that a plain quote and bracket scan reads it as PowerShell does.

The splitter in :mod:`omnigent.policies.windows_shell` knows ``'`` and ``"`` strings, brackets
and separators. Here-strings, comments glued to a value, ``--%``, a list that goes on after a
line end, escaped line breaks and commands inside a hashtable make it lose its place, and what
follows is taken for text. :func:`exact_powershell` rewrites those forms with the ones it knows.
"""

from __future__ import annotations

import re
from typing import Literal

RISKY_METHOD = r"(?:delete\w*|moveto|kill|start|invoke\w*|setaccesscontrol|encrypt|decrypt)"

_ESCAPE = r"(?P<escape>`(?:u\{(?P<code>[0-9a-f]{1,6})\}|[\s\S]))"
# A longer name is reported, not read, so that unclosed ones cost no more than this each.
_BRACED = r"(?P<braced>\$\{(?:`[\s\S]|[^`}]){0,500}+\})"
_LEXEME = re.compile(
    r"(?P<space>[^\S\n]+)"
    r"|(?P<newline>\n)"
    r"|(?P<verbatim>`?--%(?=[\s;|&(){},]|\Z))"
    r"|(?P<special>[$@]\$|\$[?^])"
    rf"|{_ESCAPE}|{_BRACED}"
    r"|(?P<here>@['\"][^\S\n]*+\n)"
    r"|(?P<single>'(?:[^']|'')*+(?:'|\Z))"
    r"|(?P<double>\")"
    r"|(?P<comment><?\#)"
    r"|(?P<open>[$@]?\(|\{)"
    r"|(?P<close>[)}])"
    r"|(?P<mark>\|\||&&|[;|&,])"
    r"|(?P<plain>[^\s`$@'\"<\#.:;|&(){},=-]++|[\s\S])",
    re.I,
)
_IN_STRING = re.compile(rf"{_ESCAPE}|{_BRACED}|(?P<plain>[^\"`$\n]++|[\s\S])", re.I)
# Calls no rule can name: the method is computed, or a risky one behind any receiver, also as
# the name that ``ForEach`` is given.
_HIDDEN_CALL = re.compile(
    rf"(?:\.|::)\s*+(?:(?P<quote>['\"]?){RISKY_METHOD}(?P=quote)|\$\{{?\w++\}}?"
    r"|\"[^\"$\n]*+\$[^\"\n]*+\"|\([^()\n]*\))\("
    r"|\.\s*+foreach\((?!\s*+(?:[{\[]|(?P<string>['\"])"
    rf"(?!{RISKY_METHOD}(?P=string))[^'\"`$\n]*+(?P=string)\s*+[,)]))",
    re.I,
)
# What a comment sign may hide on its line when it is not clear whether it starts a comment.
_LINE_HAZARD = re.compile(r"[^'\"`,<\n]*+['\"`,<]")
_VERBATIM_ARGUMENTS = re.compile(r"(?:\"[^\"\n]*+\"?|&(?!&)|[^\"\n|&])*+")
_VERBATIM_ARGUMENT = re.compile(r"(?:[^\s\"]|\"[^\"]*\"?)+")
_BOUND_PARAMETER = re.compile(r"(?:\A|[\s;|&(){},])-\w+:\Z")
# A word that is a parameter, also glued to a variable: in it a backtick escapes nothing.
_PARAMETER = re.compile(r"(?:\$[\w.\[\]]{1,200}+)?-(?:[^\W\d]|\?)")
# ``:name`` before a loop; quotes and backticks are part of the name.
_LABEL = re.compile(r":[^\W\d][^\s;|&(){},]*+")
_INDEX_END = re.compile(r"[ \t]*+\]")
_NAME_HAZARD = re.compile(r"['\"`\s;|&,#{]")
# Keywords that a command may follow, in the same statement.
_BEFORE_COMMAND = frozenset({"return", "exit", "throw"})
_ESCAPED_SPACE = {"n": "\n", "r": "\n", "t": "\t", "v": " ", "f": " "}

# Where the scan is: between tokens, behind a token that ended (``)``, a string), in a word that
# keeps ``#``, in a value that ``#`` and ``=`` end, or in a word that may be either.
_Place = Literal["between", "ended", "word", "value", "unclear"]


def closing_bracket(text: str, start: int) -> int:
    """Return the index of the ``)`` closing the ``(`` at *start*, or the text's last index."""
    depth = 0
    for index in range(start, len(text)):
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            depth -= 1
            if depth == 0:
                return index
    return len(text) - 1


def _unescaped(escape: re.Match[str]) -> str | None:
    """Return the character an escape writes when it can separate words, else ``None``."""
    if escape["code"]:
        code = int(escape["code"], 16)
        return chr(code) if code <= 0x10FFFF else None
    return _ESCAPED_SPACE.get(escape[0][1:])


def _plain_name(braced: str) -> str:
    """Spell ``${any 'name'}`` without characters that would start or end something else."""
    return "${" + _NAME_HAZARD.sub("_", braced[2:-1]) + "}"


def expandable_string(
    text: str, start: int, *, here: bool = False, unescape: bool = True
) -> tuple[str, int]:
    """Read the double-quoted string whose text begins at *start*.

    ``$( ... )`` is kept as it stands: PowerShell finds its end by counting brackets only.

    :param here: It is a here-string, which ends at a line that begins with ``"@``.
    :param unescape: See :func:`exact_powershell`.
    :returns: The text as an ordinary ``"..."`` string, and the index behind the string.
    """
    parts = ['"']
    index = start
    while index < len(text):
        if here and text.startswith('\n"@', index):
            index += 3
            break
        if text[index] == '"':
            doubled = not here and text.startswith('""', index)
            index += 2 if doubled else 1
            if not here and not doubled:
                break
            parts.append('""' if doubled else '`"')
        elif text.startswith("$(", index):
            end = closing_bracket(text, index + 1) + 1
            parts.append(text[index:end])
            index = end
        else:
            piece = _IN_STRING.match(text, index)
            assert piece is not None  # the last alternative matches any character
            index = piece.end()
            if piece["braced"]:
                parts.append(_plain_name(piece[0]))
            elif unescape and piece["escape"] and (character := _unescaped(piece)) is not None:
                parts.append("`" + character if character in '"`$' else character)
            else:
                parts.append(piece[0])
    return "".join([*parts, '"']), index


def exact_powershell(text: str, *, unescape: bool = True) -> tuple[str, list[str]]:
    """Rewrite *text* with ordinary strings, ``\\n`` line ends and no comments.

    :param unescape: Write out `` `n `` and the like, which another shell reads as line ends.
    :returns: The rewritten text, and why parts of the text cannot be checked.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    doubts: list[str] = []
    place: _Place = "between"
    first = True  # the next token is the first of its statement
    goes_on = False  # behind a comma, a pipe or ``$x.``, where a line end is only a space
    expression = False  # the statement starts with a value, so ``=`` assigns
    # Directly in a hashtable; before the ``=`` of an entry.
    table = key = False
    command_next = False  # a command here starts a statement of its own, as in ``$x = foo``
    # Per open bracket: the place behind it, and the state around it.
    brackets: list[tuple[_Place, bool, bool, bool]] = []
    clear_until = word_start = index = 0

    def begin(kind: _Place) -> None:
        """Enter a token, unless the scan is already in one that goes on."""
        nonlocal place, first, goes_on, command_next, expression, word_start
        if place in ("between", "ended"):
            word_start = start
            if command_next and kind == "word":
                out.append("\n")
            if first:
                expression = kind in ("value", "ended")
            place = kind
        first = goes_on = command_next = False

    while index < len(text):
        lexeme = _LEXEME.match(text, index)
        assert lexeme is not None  # the last alternative matches any character
        kind, token = lexeme.lastgroup, lexeme[0]
        start, index = index, lexeme.end()
        if kind == "space" or (
            kind == "escape" and token[1:].isspace() and place in ("between", "ended")
        ):
            out.append(" " if kind == "escape" else token)
            place = "between"
        elif kind == "newline":
            goes_on = goes_on or (expression and _INDEX_END.match(text, index) is not None)
            out.append(" " if goes_on else token)
            place = "between"
            if not goes_on:
                first = True
                key = table and not command_next
        elif kind == "escape" and place == "unclear" and _PARAMETER.match(text, word_start):
            out.append("``")
            index = start + 1
        elif kind == "escape":
            begin("word")
            character = _unescaped(lexeme) if unescape else None
            out.append(token if character is None else "'" + character.replace("'", "''") + "'")
        elif kind == "comment" and place in ("between", "ended", "value"):
            end = text.find("\n" if token == "#" else "#>", index)
            index = len(text) if end < 0 else end + 2 * (token == "<#")
            out.append(" ")
            place = "between"
        elif kind == "comment" or (kind == "verbatim" and place == "unclear"):
            if place == "unclear" and start >= clear_until:
                if token == "<#" or _LINE_HAZARD.match(text, index):
                    doubts.append(f"{token} inside a word may hide the rest of the line")
                    clear_until = len(text)
                else:
                    end = text.find("\n", index)
                    clear_until = len(text) if end < 0 else end
            out.append(token)
        elif kind == "here" and (
            place in ("between", "ended")
            or (place == "unclear" and text[start - 1] in "+-*/%!")
            or _BOUND_PARAMETER.search(text, max(0, start - 80), start)
        ):
            place = "between"
            begin("ended")
            if token[1] == '"':
                string, index = expandable_string(text, index - 1, here=True, unescape=unescape)
                string = string.replace("\n", "", 1)  # the end of the header line
            else:
                end = text.find("\n'@", index - 1)
                end = len(text) if end < 0 else end
                string = "'" + text[index:end].replace("'", "''") + "'"
                index = end + 3
            out.append(string)
        elif kind == "here":  # ``word@'`` is a word with a string in it
            out.append("@")
            index = start + 1
        elif kind == "single":
            begin("ended")
            out.append(token)
        elif kind == "double":
            begin("ended")
            string, index = expandable_string(text, index, unescape=unescape)
            out.append(string)
        elif kind == "verbatim" and (
            place != "word" or _BOUND_PARAMETER.search(text, max(0, start - 80), start)
        ):
            arguments = _VERBATIM_ARGUMENTS.match(text, index)
            assert arguments is not None  # it matches an empty text too
            index = arguments.end()
            for argument in _VERBATIM_ARGUMENT.findall(arguments[0]):
                out.append(" '" + argument.replace('"', "").replace("'", "''") + "'")
            place = "between"
            first = goes_on = command_next = False
        elif kind == "open":
            glued = token == "$(" and place not in ("between", "ended")
            brackets.append((place if glued else "ended", table, key, expression or first))
            before = text[max(0, start - 1) : start]
            table = key = token == "{" and before == "@"
            if token == "{" and before in ("$", "'", '"'):
                out.append(" ")  # a script block; ``${`` starts a name
            out.append(token)
            place = "between"
            first, goes_on, command_next = True, False, False
        elif kind == "close":
            out.append(token)
            place, table, key, expression = (
                brackets.pop() if brackets else ("ended", False, False, False)
            )
            first = goes_on = command_next = False
        elif kind == "mark":
            out.append(token)
            place = "between"
            goes_on = token in (",", "|", "||", "&&")
            expression = token == "," and (expression or first)
            first = token != "," and not (token == "&" and first)  # ``& $name`` runs a command
            command_next = False
            if token == ";":
                key = table
        elif token == "=" and (key or expression):
            out.append(token)
            place = "between"
            first = command_next = True
            key = False
        elif (
            place == "between"
            and text[index : index + 1] in tuple(" \t`")
            and (
                (first and token.lower() in _BEFORE_COMMAND)
                or (expression and token.lower() == "in")
            )
        ):
            begin("word")
            out.append(token)
            first = command_next = True
        elif place == "between" and token == ":" and (label := _LABEL.match(text, start)):
            begin("ended")
            out.append("'" + label[0].replace("'", "''") + "'")
            index = label.end()
        elif place in ("between", "ended") and token[0] == "]":  # a token of its own
            begin("ended")
            index = start + len(token) - len(token.lstrip("]"))
            out.append(text[start:index])
        else:
            if place == "ended" and token[0] in ".:[":
                begin("value")
            elif token[0] in "$[":
                begin("value" if first else "unclear")
            else:
                number = token[0].isdigit() or (token == "." and text[index : index + 1].isdigit())
                begin("unclear" if number or token[0] in "@+-!=" else "word")
            goes_on = expression and token.endswith((".", ":", "["))
            if token.endswith((">", "<")):
                place = "between"  # the target of a redirection is a token of its own
            if token[0] in ".:" and (call := _HIDDEN_CALL.match(text, start)):
                doubts.append(re.sub(r"\s+", "", call[0])[:-1] + "() cannot be checked")
            if token == "$" and text.startswith("{", index):
                doubts.append("a variable name cannot be read")
            out.append(_plain_name(token) if kind == "braced" else token)
    return "".join(out), list(dict.fromkeys(doubts))
