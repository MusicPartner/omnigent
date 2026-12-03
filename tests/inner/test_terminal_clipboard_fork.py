"""Fork-owned tests for terminal_clipboard, kept out of the upstream test file."""

from __future__ import annotations

import io
import sys
from unittest.mock import Mock

import pytest

from omnigent.inner import terminal_clipboard as clipboard


@pytest.mark.parametrize(
    "args,expected", [([], 1), (["-pboard", "find"], 2), (["-Prefer", "rtf"], 2), (["--read"], 2)]
)
def test_helper_cli_fails_closed_without_a_bridge(
    monkeypatch: pytest.MonkeyPatch, args: list[str], expected: int
) -> None:
    copy = Mock(return_value=False)
    monkeypatch.setattr(clipboard, "_copy_to_terminal", copy)
    monkeypatch.setattr(sys, "argv", ["pbcopy", "missing-bridge", *args])
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"must not copy")))

    assert clipboard._main() == expected
    if args:
        copy.assert_not_called()
    else:
        copy.assert_called_once_with("missing-bridge", b"must not copy")


def test_helper_cli_rejects_empty_copies_without_contacting_bridge(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    copy = Mock()
    monkeypatch.setattr(clipboard, "_copy_to_terminal", copy)
    monkeypatch.setattr(sys, "argv", ["pbcopy", "missing-bridge"])
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"")))

    assert clipboard._main() == 1
    assert "does not support clearing the clipboard" in capsys.readouterr().err
    copy.assert_not_called()
