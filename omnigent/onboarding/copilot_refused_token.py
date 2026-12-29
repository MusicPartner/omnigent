"""What a person learns when GitHub refuses the token of omnigent's ``copilot:`` settings.

That token goes before ``copilot login`` in all three forms of GitHub Copilot, so an expired one
stops them all, and signing in again does not help. The session that sees the refusal says so, and
leaves a note for the account in Settings. The note holds a part of the token's hash, never the
token.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from pathlib import Path

_logger = logging.getLogger(__name__)

STORED_TOKEN_HINT = (
    "This host has a GitHub token in Omnigent's own settings, which goes before `copilot login`. "
    "Run `omnigent setup` on this host and open GitHub Copilot (SDK) there to replace or remove "
    "it. Without it, `copilot login` counts again."
)
_NOTE = "copilot-refused-token.json"
# A refusal can end without a new token, for example when an organization allows Copilot again.
_NOTE_COUNTS_S = 24 * 60 * 60
# The Copilot program names no status when it has no usable sign-in at all ("authentication info").
_NOT_SIGNED_IN = re.compile(
    r"bad credentials|not authenticated|not signed in|"
    r"(?<!proxy )authentication (?:failed|required|info)",
    re.IGNORECASE,
)
_UNAUTHORIZED = re.compile(r"\b401\b")
# GitHub knows the token and refuses something else: a policy, a model, too many requests; or it
# is the proxy that wants a sign-in.
_ANOTHER_STATUS = re.compile(r"\b(?:403|407|429)\b")


def token_mark(token: str | None) -> str | None:
    """What tells *token* from another one without being it."""
    return hashlib.sha256(token.encode()).hexdigest()[:16] if token else None


def stored_token_mark() -> str | None:
    """The mark of the token that sessions of this host resolve now, if there is one."""
    from omnigent.onboarding.copilot_auth import resolve_copilot_github_token

    try:
        return token_mark(resolve_copilot_github_token())
    except Exception:  # a credential store that cannot be read must not hide the refusal itself
        _logger.debug("Could not read the stored GitHub token", exc_info=True)
        return None


def _is_refusal(message: str) -> bool:
    if _UNAUTHORIZED.search(message):
        return True
    return bool(_NOT_SIGNED_IN.search(message)) and not _ANOTHER_STATUS.search(message)


def explain_token_refusal(message: str, token: str) -> str:
    """:func:`explain_refusal` for a session whose *token* can also be the agent's own."""
    if not _is_refusal(message):
        return message
    mark = token_mark(token)
    return explain_refusal(message, mark if mark == stored_token_mark() else None)


def explain_refusal(message: str, mark: str | None) -> str:
    """Return *message*, with the way out where GitHub refused the stored token.

    :param mark: The mark of the stored token that the session signed in with, else ``None``.
    """
    from omnigent.onboarding.copilot_cli_login import redact_token_text

    if mark is None or not _is_refusal(message):
        return message
    note_refusal(mark)
    return f"GitHub Copilot could not sign in ({redact_token_text(message)}). {STORED_TOKEN_HINT}"


def _note_path() -> Path:
    from omnigent.process_logging import data_dir

    return data_dir() / _NOTE


def note_refusal(mark: str) -> None:
    """Leave the note for Settings."""
    from omnigent.windows_file_locks import write_json_with_retry

    try:
        path = _note_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json_with_retry(path, {"token": mark, "at": time.time()})
    except OSError:
        _logger.warning("Could not note the refused GitHub token", exc_info=True)


def forget_refusal() -> None:
    """GitHub took the stored token."""
    try:
        _note_path().unlink(missing_ok=True)
    except OSError:
        _logger.debug("Could not remove the note of a refused token", exc_info=True)


def note_accepted(mark: str | None) -> None:
    """A turn worked with the token of *mark*: take away the note of its refusal, if any."""
    if was_refused(mark):
        forget_refusal()


def was_refused(mark: str | None) -> bool:
    """Whether GitHub refused the token of *mark* lately."""
    if mark is None:
        return False
    try:
        note = json.loads(_note_path().read_text(encoding="utf-8"))
        return note["token"] == mark and time.time() - note["at"] < _NOTE_COUNTS_S
    except (OSError, ValueError, KeyError, TypeError):
        return False
