"""One spelling for Windows paths: expand 8.3 short names such as ``USERNA~1.ABC``.

Windows often sets ``TEMP``/``TMP`` in short form when the user name is long or has a
dot, while other tools resolve the same folder to its long form. Comparing the two
spellings fails, so Omnigent expands short names where paths enter it.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

from omnigent._platform import IS_WINDOWS

# Temp roots that reach Omnigent and its children through the environment.
_TEMP_VARIABLES = ("TEMP", "TMP", "TMPDIR", "OMNIGENT_HARNESS_TMP_PARENT")
_DOS_DEVICE = re.compile(r"CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]", re.I)


def is_dos_device_name(name: str) -> bool:
    """Whether a component names a DOS device, even with spaces before an extension."""
    return _DOS_DEVICE.fullmatch(name.partition(".")[0].rstrip(" ")) is not None


def long_path(path: str) -> str:
    """Return *path* with 8.3 short names expanded; components that do not exist are kept.

    ``GetLongPathNameW`` only renames components and never follows links, so the
    result names the same entry as *path*. Non-Windows paths are returned unchanged.
    """
    if not IS_WINDOWS or "~" not in path:
        return path
    import ctypes

    # Windows-only in ctypes, so not in the type stubs other platforms use.
    kernel32: Any = vars(ctypes)["WinDLL"]("kernel32", use_last_error=True)
    get_long_path = kernel32.GetLongPathNameW
    head, missing = path, []
    while True:
        buffer = ctypes.create_unicode_buffer(32768)
        if get_long_path(head, buffer, len(buffer)):
            return os.path.join(buffer.value, *reversed(missing))
        parent, name = os.path.split(head)
        if parent == head:
            return path
        missing.append(name)
        head = parent


def without_verbatim_prefix(path: str) -> str:
    """Return *path* without a ``\\\\?\\`` (or ``\\\\?\\UNC\\``) prefix.

    ``os.path.realpath`` keeps the prefix when it cannot confirm the plain spelling, which
    happens while another thread creates or renames a component, so one call can return
    ``\\\\?\\C:\\a\\b`` and the next ``C:\\a\\b`` for the same entry. Both name it.
    """
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[len("\\\\?\\UNC\\") :]
    if path.startswith("\\\\?\\"):
        return path[len("\\\\?\\") :]
    return path


def same_entry(one: str | Path, other: str | Path) -> bool:
    """Whether two paths name one entry, also where they differ in upper and lower case.

    Windows ignores case in most folders, but not in those of WSL or with case sensitivity on.
    So names that differ in case must be the same entry on disk. No link is followed: a folder
    that only links to the other one is not the same. In doubt the answer is no.
    """
    one, other = Path(os.path.abspath(one)), Path(os.path.abspath(other))
    if os.path.normcase(one) != os.path.normcase(other):
        return False

    def one_on_disk(a: Path, b: Path) -> bool:
        found = os.lstat(a)
        # A file system without file numbers reports 0 for every entry.
        return bool(found.st_ino) and os.path.samestat(found, os.lstat(b))

    try:
        return all(
            a.name == b.name or one_on_disk(a, b)
            for a, b in zip((one, *one.parents), (other, *other.parents), strict=True)
        )
    except OSError:
        return False


def normalize_temp_environment(environ: MutableMapping[str, str] | None = None) -> None:
    """Rewrite the temp-root variables in long form so this process and its children agree."""
    if not IS_WINDOWS:
        return
    environ = os.environ if environ is None else environ
    changed = False
    for name in _TEMP_VARIABLES:
        value = environ.get(name)
        if value and "~" in value:
            expanded = long_path(value)
            if expanded != value:
                environ[name] = expanded
                changed = True
    if changed and environ is os.environ:
        tempfile.tempdir = None  # recompute from the rewritten variables
