"""Fork tests: the manual db-upgrade command in schema errors pastes into the host shell."""

from __future__ import annotations

import os

import pytest

from omnigent.db import utils


def test_windows_upgrade_command_keeps_single_backslashes(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Windows SQLite path is quoted for PowerShell, not doubled by ``repr``."""
    monkeypatch.setattr(os, "name", "nt")
    uri = r"sqlite:///C:\data\it's here\chat.db"

    assert utils._shell_quoted_uri(uri) == r"'sqlite:///C:\data\it''s here\chat.db'"


def test_posix_upgrade_command_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "name", "posix")

    assert (
        utils._shell_quoted_uri("sqlite:////srv/data/chat.db") == "'sqlite:////srv/data/chat.db'"
    )
