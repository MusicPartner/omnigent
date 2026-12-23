"""Fork-owned classification of shell here-document bodies.

Upstream ``omnigent.policies.builtins._shell`` refuses every here-document. The fork
splits them instead and calls :func:`apply_heredoc_body` for each body, so an agent can
run ``cat > f <<'EOF'`` or ``python - <<'EOF'`` without approval.

A body is only dropped as inert data when the command reading it is on an allow-list
of readers that never run their stdin. A POSIX shell's body is analysed as a ``-c``
command; a scripting interpreter's body is kept in its command line, so the policies
judge it like ``python -c BODY``. Any other reader (``source /dev/stdin``, ``fish``,
``ssh host``, ``docker exec -i c bash``, ``while read ... done``) stays unclassifiable.
"""

from __future__ import annotations

import re
import shlex
from typing import Literal, NamedTuple

HEREDOC_UNSUPPORTED = "Shell here-documents require approval"
# An unquoted here-document body expands these, so its content is not literal.
_HEREDOC_EXPANSION = re.compile(r"\$\(|`|\$\{")
# Readers that treat stdin as data and never run it.
_DATA_READERS = frozenset(
    {
        "cat",
        "tee",
        "head",
        "tail",
        "wc",
        "sort",
        "uniq",
        "tr",
        "cut",
        "grep",
        "egrep",
        "fgrep",
        "diff",
        "cmp",
        "base64",
        "md5sum",
        "sha1sum",
        "sha256sum",
        "jq",
    }
)
# git / gh subcommands whose stdin is a message, patch or object. Neither tool lets an
# alias shadow a built-in subcommand, so the name is enough.
_DATA_SUBCOMMANDS = {
    "git": frozenset(
        {
            "commit",
            "tag",
            "notes",
            "apply",
            "am",
            "hash-object",
            "mktag",
            "mktree",
            "cat-file",
            "check-ignore",
            "check-attr",
            "update-index",
        }
    ),
    "gh": frozenset({"pr", "issue", "release", "api", "gist"}),
}
# git / gh options before the subcommand that take a separate value.
_TOOL_VALUE_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "-R", "--repo"})
_CODE_INTERPRETER = re.compile(r"^(?:python[\d.]*|perl|ruby)$")

ReaderKind = Literal["data", "script", "code", "opaque"]


class Heredoc(NamedTuple):
    delimiter: str
    strip_tabs: bool
    quoted: bool
    owner: int | None  # index of the reading command's segment, if it will be kept


def skip_heredoc_bodies(
    command: str, start: int, heredocs: list[Heredoc]
) -> tuple[int, list[str]] | None:
    """Locate here-document terminators; return the end offset and each body."""
    i = start
    bodies: list[str] = []
    for heredoc in heredocs:
        body_start = i
        while i < len(command):
            end = command.find("\n", i)
            line = command[i:] if end < 0 else command[i:end]
            line_start = i
            i = len(command) if end < 0 else end + 1
            if (line.lstrip("\t") if heredoc.strip_tabs else line) == heredoc.delimiter:
                bodies.append(command[body_start:line_start])
                break
        else:
            return None
    return i, bodies


def _subcommand(arguments: list[str]) -> str | None:
    """Return the subcommand of a ``git`` / ``gh`` argument list, skipping global options."""
    index = 0
    while index < len(arguments) and arguments[index].startswith("-"):
        index += 2 if arguments[index] in _TOOL_VALUE_OPTIONS else 1
    return arguments[index] if index < len(arguments) else None


def _behind_winpty(tokens: list[str]) -> bool:
    """Whether ``winpty`` starts the command. It wants a terminal, so no body is meant for it."""
    from omnigent.policies.builtins import _shell

    skipped = tokens[: len(tokens) - len(_shell.real_invocation_tokens(tokens))]
    return any(token.rsplit("/", 1)[-1] == "winpty" for token in skipped)


def heredoc_reader_kind(segment: str, depth: int = 0) -> ReaderKind:
    """
    Classify the command that reads a here-document.

    :param segment: The reading command's segment, e.g. ``"cat > notes.txt"``.
    :param depth: Nesting of ``sh -c '...'`` readers already unwrapped.
    :returns: ``"data"`` for an allow-listed reader, ``"script"`` for a POSIX shell
        that runs the body, ``"code"`` for an interpreter whose program is the body,
        otherwise ``"opaque"``.
    """
    from omnigent.policies.builtins import _shell

    if depth > _shell.MAX_SHELL_NESTING:
        return "opaque"
    try:
        words = shlex.split(segment)
    except ValueError:
        return "opaque"
    if depth and _behind_winpty(words):
        return "opaque"
    tokens = _shell.real_invocation_tokens(words)
    if not tokens:
        return "data"  # a bare redirection, e.g. ``> notes.txt <<'EOF'``
    head = re.split(r"[\\/]", tokens[0])[-1].lower().removesuffix(".exe")
    if head in _shell.SHELL_INTERPRETERS:
        inner = _shell.unwrap_shell_command(tokens)
        if inner is None:
            return "script"
        # ``bash -c 'cat' <<EOF`` feeds the body to the commands in the string.
        try:
            inner_segments = _shell.split_command_segments(inner)
        except ValueError:
            return "opaque"
        kinds = {heredoc_reader_kind(part, depth + 1) for part in inner_segments}
        return "data" if kinds <= {"data"} else "opaque"
    if head in _DATA_READERS:
        return "data"
    if head in _DATA_SUBCOMMANDS:
        allowed = _DATA_SUBCOMMANDS[head]
        return "data" if _subcommand(tokens[1:]) in allowed else "opaque"
    if _CODE_INTERPRETER.match(head) or _shell.spawns_gated_command_as_child(tokens):
        return "code"
    return "opaque"


def apply_heredoc_body(
    heredoc: Heredoc, body: str, segments: list[str], rewritten: set[int]
) -> str | None:
    """
    Fold one here-document body into *segments*.

    A data reader's body is dropped. A POSIX shell's body rewrites that command to
    ``<command> -c <body>`` so the usual unwrapping classifies it; an interpreter's
    body is appended to its command line, where the policies judge it like an inline
    program. A second body for the same command stays unclassifiable.

    :returns: An unsupported-syntax reason, or ``None`` when the body is classified.
    """
    if not heredoc.quoted and _HEREDOC_EXPANSION.search(body):
        return HEREDOC_UNSUPPORTED
    owner = heredoc.owner
    if owner is None or owner >= len(segments) or owner in rewritten:
        return HEREDOC_UNSUPPORTED
    kind = heredoc_reader_kind(segments[owner])
    if kind == "opaque":
        return HEREDOC_UNSUPPORTED
    # The policies judge the body, and ask as well.
    reason = HEREDOC_UNSUPPORTED if _behind_winpty(shlex.split(segments[owner])) else None
    if kind == "script":
        segments[owner] = f"{segments[owner].strip()} -c {shlex.quote(body)}"
        rewritten.add(owner)
    elif kind == "code":
        segments[owner] = f"{segments[owner].strip()} {shlex.quote(body)}"
        rewritten.add(owner)
    return reason
