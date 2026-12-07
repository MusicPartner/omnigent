"""Every multiplexer argv starts from one helper, never a literal ``tmux``."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from omnigent.native import mux as native_mux

_SOURCE_ROOT = Path(native_mux.__file__).resolve().parents[1]
_HELPER_FILE = Path(native_mux.__file__).resolve()
# An argv head: a list opening with the literal, or an own-line literal followed by "-S".
_LITERAL_ARGV = re.compile(
    r'(?<!`)\[\s*"tmux"\s*,|^\s*"tmux",\s*(?:"-S"\s*,?\s*)?$|execvp\(\s*"tmux"', re.M
)


def test_mux_program_is_tmux_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_mux, "_HOST_MUX_IS_WINDOWS", False)
    assert native_mux.mux_program() == "tmux"


def test_mux_program_is_psmux_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_mux, "_HOST_MUX_IS_WINDOWS", True)
    monkeypatch.setattr(native_mux, "psmux_on_path", lambda: "/opt/bin/psmux")
    assert native_mux.mux_program() == "/opt/bin/psmux"


def test_mux_program_falls_back_to_bare_psmux_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_mux, "_HOST_MUX_IS_WINDOWS", True)
    monkeypatch.setattr(native_mux, "psmux_on_path", lambda: None)
    assert native_mux.mux_program() == "psmux"


def test_no_literal_tmux_argv_outside_the_helper() -> None:
    offenders = []
    for path in sorted(_SOURCE_ROOT.rglob("*.py")):
        if path == _HELPER_FILE:
            continue
        text = path.read_text(encoding="utf-8")
        for match in _LITERAL_ARGV.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            offenders.append(f"{path.relative_to(_SOURCE_ROOT.parent).as_posix()}:{line}")
    assert offenders == [], "use omnigent.native.mux.mux_program() instead of a literal tmux"
