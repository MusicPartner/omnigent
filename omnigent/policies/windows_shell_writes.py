"""Find the file paths a shell command writes, for path-confinement policies.

Covers redirections and the common write verbs of PowerShell, cmd and POSIX shells.
A path written through an interpreter's own API (``python -c``, ``.NET``) is out of
reach; the shell policies already ask about commands they cannot read.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from omnigent.policies.windows_shell import analyze_command, split_statements

_REDIRECT = re.compile(r"^(?:\d*|&)>>?(?P<target>.*)$")
_SINKS = frozenset({"/dev/null", "$null", "nul", "nul:", "con", "/dev/stdout", "/dev/stderr"})

# Verbs whose first positional argument (or -Path) is the file written.
_WRITE_TARGET_VERBS = frozenset(
    {
        "set-content",
        "sc",
        "add-content",
        "ac",
        "out-file",
        "tee-object",
        "new-item",
        "ni",
        "export-csv",
        "touch",
    }
)
# Verbs whose last positional argument (or -Destination) is the file written.
_DESTINATION_VERBS = frozenset(
    {"cp", "copy", "copy-item", "mv", "move", "move-item", "mi", "rename-item", "ren", "install"}
)
# ``tee`` writes every positional argument.
_ALL_POSITIONAL_VERBS = frozenset({"tee"})
_PATH_PARAMETERS = frozenset({"-path", "-literalpath", "-filepath", "-destination"})
# PowerShell parameters whose value is not a path.
_OTHER_VALUE_PARAMETERS = frozenset(
    {
        "-value",
        "-encoding",
        "-itemtype",
        "-type",
        "-stream",
        "-width",
        "-inputobject",
        "-name",
        "-delimiter",
        "-erroraction",
        "-ea",
        "-include",
        "-exclude",
        "-filter",
    }
)


def _verb(token: str) -> str:
    name = token.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name.removesuffix(".exe")


def _redirect_targets(tokens: Sequence[str]) -> list[str]:
    targets: list[str] = []
    for index, token in enumerate(tokens):
        match = _REDIRECT.match(token)
        if match is None or match.group("target").startswith("&"):
            continue
        target = match.group("target") or (tokens[index + 1] if index + 1 < len(tokens) else "")
        if target:
            targets.append(target)
    return targets


def _verb_targets(tokens: Sequence[str]) -> list[str]:
    if not tokens:
        return []
    verb = _verb(tokens[0])
    if verb not in _WRITE_TARGET_VERBS | _DESTINATION_VERBS | _ALL_POSITIONAL_VERBS:
        return []
    named: list[str] = []
    positional: list[str] = []
    skip_value = False
    pending_path = False
    for token in tokens[1:]:
        if pending_path:
            named.append(token)
            pending_path = False
            continue
        if skip_value:
            skip_value = False
            continue
        lowered = token.lower()
        if lowered in _PATH_PARAMETERS:
            pending_path = True
        elif lowered in _OTHER_VALUE_PARAMETERS:
            skip_value = True
        elif lowered.split(":", 1)[0] in _PATH_PARAMETERS and ":" in lowered:
            named.append(token.split(":", 1)[1])
        elif not token.startswith("-"):
            positional.append(token)
    if verb in _ALL_POSITIONAL_VERBS:
        return named + positional
    if verb in _DESTINATION_VERBS:
        return named[-1:] or positional[-1:]
    return named[:1] or positional[:1]


def shell_write_targets(command: str | Sequence[str]) -> list[str]:
    """Return the file paths a shell command writes or creates.

    :param command: The command text, or an argv list such as
        ``["pwsh", "-Command", "Set-Content C:\\x.txt hi"]``.
    :returns: Paths as written in the command; sinks such as ``/dev/null`` are left out.
    """
    text = command if isinstance(command, str) else " ".join(command)
    statements = [
        statement
        for source in (text, *analyze_command(command, powershell=True).commands)
        for statement in split_statements(source, escape="`")
    ]
    paths = [
        path
        for tokens in statements
        for path in (*_redirect_targets(tokens), *_verb_targets(tokens))
    ]
    return list(dict.fromkeys(path for path in paths if path.lower() not in _SINKS))
