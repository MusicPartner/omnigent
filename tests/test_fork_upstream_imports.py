"""Every upstream name that fork-owned code imports still exists, also inside functions."""

from __future__ import annotations

import ast
from pathlib import Path

from dev.fork.missing_upstream_imports import (
    defined_names,
    missing_upstream_imports,
    upstream_imports,
)
from tests._helpers.fork_manifest import ROOT


def test_every_upstream_import_of_fork_code_resolves() -> None:
    assert missing_upstream_imports(ROOT) == [], (
        "upstream removed or moved these names; find what replaced each one and change the "
        "fork code that imports it"
    )


def test_a_tree_without_the_imported_modules_reports_them(tmp_path: Path) -> None:
    rows = missing_upstream_imports(tmp_path)
    assert any(row.startswith("omnigent/_fork/") for row in rows)


def test_imports_are_found_at_any_depth_and_only_from_upstream() -> None:
    source = (
        "import os\n"
        "import omnigent.cli\n"
        "from omnigent._fork import patches\n"
        "class Gate:\n"
        "    def check(self):\n"
        "        from ..server.app import create_app\n"
    )
    assert set(upstream_imports(source, "omnigent/inner/probe.py")) == {
        (2, "omnigent.cli", ""),
        (6, "omnigent.server.app", "create_app"),
    }


def test_only_names_of_the_module_itself_count_as_defined() -> None:
    module = ast.parse(
        "import a.b\n"
        "from c import d as e\n"
        "try:\n"
        "    f: int = 1\n"
        "except OSError:\n"
        "    g = h = 2\n"
        "class I:\n"
        "    j = 3\n"
        "def k(l):\n"
        "    m = 4\n"
        "    def n(): ...\n"
        "TABLE = {'lazy': 'x.y'}\n"
    )
    names = {"a", "e", "f", "g", "h", "I", "k", "TABLE"}
    assert defined_names(module) == names
    served = ast.parse(ast.unparse(module) + "\ndef __getattr__(name): return TABLE[name]\n")
    assert {"lazy", *names} <= defined_names(served)
