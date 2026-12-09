"""The local credential key file on Windows: owner-only ACL, safe against a racing creator.

Mode ``0o600`` sets no ACL on Windows, so a new key file inherited its folder's
access. The file now gets an owner-only DACL before the key is written. Two
server processes starting together may both find the file missing; the one
that loses the exclusive create reads the winner's key instead of failing.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from omnigent.inner.windows_private_path import protect_private_path

# How long a losing creator waits for the winner to write the key.
_WINNER_WAIT_SECONDS = 5.0
_POLL_SECONDS = 0.05


def _read_existing(path: Path, cipher: Any) -> bytes:
    deadline = time.monotonic() + _WINNER_WAIT_SECONDS
    text = path.read_text(encoding="ascii")
    while not text.strip() and time.monotonic() < deadline:
        time.sleep(_POLL_SECONDS)
        text = path.read_text(encoding="ascii")
    return cipher._decode_key(text, "The credential key file")


def read_key_file(path: Path, cipher: Any) -> bytes:
    """Read the key file at *path*, creating it owner-only when absent.

    :param path: Key file, e.g. ``OMNIGENT_CREDENTIAL_LOCAL_KEY_FILE``.
    :param cipher: The ``local_cipher`` module, for key generation and decoding.
    :raises LocalKeyError: When the file does not hold a valid key.
    :raises OSError: When the file cannot be created or protected.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0))
    except FileExistsError:
        return _read_existing(path, cipher)
    key = cipher.generate_local_key()
    try:
        protect_private_path(path, directory=False)
        os.write(fd, (key + "\n").encode("ascii"))
    except BaseException:
        os.close(fd)
        path.unlink(missing_ok=True)
        raise
    os.close(fd)
    cipher._logger.info("credential_store: created the local key file")
    return cipher._decode_key(key, "The credential key file")
