"""``Path.resolve`` without the ``\\\\?\\`` prefix Windows' realpath can leave on a racing path.

Non-strict ``ntpath.realpath`` strips the extended-length prefix only when the stripped path
still resolves the same; a directory created or renamed by another thread in between leaves
it on (``\\\\?\\C:\\cache\\agent``). Comparing that to the plain path then reads as a link
redirect. Only the prefix goes: any real redirect still yields a different path.
"""

from __future__ import annotations

from pathlib import Path

from omnigent._platform import IS_WINDOWS

_EXTENDED = "\\\\?\\"
_EXTENDED_UNC = "\\\\?\\UNC\\"


def resolve_plain(path: Path) -> Path:
    """Resolve *path* non-strictly; on Windows, drop an extended-length prefix.

    :param path: The path to resolve, e.g. ``Path("C:/cache/agent")``.
    :returns: The resolved path, e.g. ``Path("C:/cache/agent")``, never ``\\\\?\\C:\\...``.
    """
    resolved = path.resolve(strict=False)
    if not IS_WINDOWS:
        return resolved
    text = str(resolved)
    if text.startswith(_EXTENDED_UNC):
        return Path("\\\\" + text[len(_EXTENDED_UNC) :])
    if text.startswith(_EXTENDED):
        return Path(text[len(_EXTENDED) :])
    return resolved
