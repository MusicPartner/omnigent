"""CLI and terminal frontends show and match paths the same way on Windows and POSIX."""

from __future__ import annotations

from pathlib import Path

import click
import pytest
from omnigent_ui_sdk.terminal._completer import _FileMentionCompleterCore, _walk_files
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from omnigent.cli import _require_existing_sqlite_db
from omnigent.repl._session_log import collect_log_files


def test_file_mention_completes_a_typed_subdirectory_path(tmp_path: Path) -> None:
    """``@src/`` completes files in ``src`` even where the OS separator is a backslash."""
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "app.py").touch()
    assert _walk_files(str(tmp_path)) == ["src/pkg/app.py"]

    completer = _FileMentionCompleterCore(cwd=str(tmp_path))
    completions = completer.get_completions(
        Document("@src/pkg/a", cursor_position=10), CompleteEvent()
    )
    assert [completion.text for completion in completions] == ["@src/pkg/app.py"]


def test_log_archive_names_use_forward_slashes(tmp_path: Path) -> None:
    first = tmp_path / "a" / "logs" / "cli.log"
    second = tmp_path / "b" / "logs" / "cli.log"
    for path in (first, second):
        path.parent.mkdir(parents=True)
        path.write_text("x", encoding="utf-8")

    assert [name for _, name in collect_log_files([first, second])] == [
        "logs/01-cli.log",
        "logs/cli.log",
    ]


def test_missing_database_message_names_the_path_verbatim(tmp_path: Path) -> None:
    """The path is printed as typed, without repr's doubled Windows backslashes."""
    missing = tmp_path / "no-such-dir" / "chat.db"
    with pytest.raises(click.ClickException) as raised:
        _require_existing_sqlite_db(f"sqlite:///{missing}")
    assert f"'{missing}' does not exist" in raised.value.message
