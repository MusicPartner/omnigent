"""A literal ``tmux`` argv head is rewritten for the host, or does not reach Windows."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from omnigent._fork.mux_proxies import MUX_PROXIED_MODULES
from omnigent.native import mux as native_mux
from omnigent.native.windows_harness_gate import PSMUX_UNVERIFIED_LOAD_BUFFER_HARNESSES
from omnigent.windows_cli_common import _LOCAL_ATTACH_HARNESSES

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


def _module_path(module_name: str) -> Path:
    return _SOURCE_ROOT.parent.joinpath(*module_name.split(".")).with_suffix(".py")


_PROXIED_PATHS = {_module_path(module) for module, _ in MUX_PROXIED_MODULES}
# Never started on Windows; a harness the gate lets through needs its proxies back.
_REFUSED_DIRS = {
    _SOURCE_ROOT / "harnesses" / f"{name}_native"
    for name in PSMUX_UNVERIFIED_LOAD_BUFFER_HARNESSES
}
# Only the console attach spawns tmux there; ``windows_cli_common`` refuses it on Windows.
_REFUSED_ATTACH_PATHS = {
    _module_path(f"omnigent.harnesses.{name}_native.main") for name in _LOCAL_ATTACH_HARNESSES
}
# Supported literal argv shapes; the module proxy rewrites both at call time.
_PROXIED_SHAPES = {
    "asyncio": re.compile(r'asyncio\.create_subprocess_exec\(\s*"tmux"'),
    "subprocess": re.compile(r'subprocess\.run\(\s*(?:#[^\n]*\s*)*\[\s*"tmux"'),
}
# Literal argv heads each proxied module spawns; a new call site needs a new review.
_PROXIED_ARGV_HEADS = {
    "omnigent.repl._tmux_pane": 6,
    "omnigent.inner.terminal": 1,
    "omnigent.harnesses.codex_native.process_registry": 2,
    "omnigent.harnesses.qwen_native.bridge": 1,
    "omnigent.harnesses.copilot_native.bridge": 3,
    **{f"omnigent.harnesses.{name}_native.main": 1 for name in ("pi", "qwen")},
}


def test_proxied_modules_are_pinned() -> None:
    assert _PROXIED_ARGV_HEADS.keys() == {module for module, _ in MUX_PROXIED_MODULES}


@pytest.mark.parametrize(("module_name", "library_name"), MUX_PROXIED_MODULES)
def test_proxied_module_tmux_argv_uses_a_supported_shape(
    module_name: str, library_name: str
) -> None:
    text = _module_path(module_name).read_text(encoding="utf-8")
    expected = _PROXIED_ARGV_HEADS[module_name]
    shaped = len(_PROXIED_SHAPES[library_name].findall(text))
    heads = len(_LITERAL_ARGV.findall(text))
    assert (shaped, heads) == (expected, expected), (
        f"{module_name} spawns tmux in a shape its {library_name} proxy does not cover "
        f"(or the call count changed); route it through mux_program() or extend the proxy"
    )


# The Claude bridge keeps upstream's heads: ``run_mux`` replaces the program in four of
# them, and the fifth (the repaint signal) returns before spawning on Windows.
_CLAUDE_BRIDGE_PATH = _module_path("omnigent.harnesses.claude_native.bridge")


def test_claude_bridge_tmux_argv_runs_through_run_mux() -> None:
    text = _CLAUDE_BRIDGE_PATH.read_text(encoding="utf-8")
    heads = len(_LITERAL_ARGV.findall(text))
    assert (heads, text.count("windows_bridge.run_mux(")) == (5, 4)


def test_no_literal_tmux_argv_outside_the_helper() -> None:
    offenders = []
    for path in sorted(_SOURCE_ROOT.rglob("*.py")):
        if path in {_HELPER_FILE, _CLAUDE_BRIDGE_PATH} or path in _PROXIED_PATHS:
            continue
        if path.parent in _REFUSED_DIRS or path in _REFUSED_ATTACH_PATHS:
            continue
        text = path.read_text(encoding="utf-8")
        for match in _LITERAL_ARGV.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            offenders.append(f"{path.relative_to(_SOURCE_ROOT.parent).as_posix()}:{line}")
    assert offenders == [], "use omnigent.native.mux.mux_program() instead of a literal tmux"
