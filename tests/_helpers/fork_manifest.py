"""Which fork feature owns which file, read from ``omnigent/_fork/features.py``."""

from __future__ import annotations

import ast
import os
import re
from functools import cache
from pathlib import Path

from omnigent._fork.features import FEATURES

ROOT = Path(__file__).resolve().parents[2]
_SCAN_DIRS = ("omnigent", "web/src", "dev/fork", "dev/windows_launcher")
_SKIPPED_DIRS = {"__pycache__", "node_modules"}


@cache
def _glob_regex(pattern: str) -> re.Pattern[str]:
    """``**/`` spans any number of directories, ``*`` stays inside one path segment."""
    parts = re.split(r"(\*\*/|\*)", pattern)
    body = "".join({"**/": "(?:.*/)?", "*": "[^/]*"}.get(part, re.escape(part)) for part in parts)
    return re.compile(body + r"\Z")


def matches(patterns: tuple[str, ...], path: str) -> bool:
    return any(_glob_regex(pattern).match(path) for pattern in patterns)


@cache
def repo_files() -> tuple[str, ...]:
    found: list[str] = []
    for scan_dir in _SCAN_DIRS:
        for directory, subdirectories, names in os.walk(ROOT / scan_dir):
            subdirectories[:] = [d for d in subdirectories if d not in _SKIPPED_DIRS]
            found += [
                (Path(directory) / name).relative_to(ROOT).as_posix()
                for name in names
                if not name.endswith(".pyc")
            ]
    return tuple(found)


@cache
def owners(path: str) -> tuple[str, ...]:
    """The features that name *path* in full, else those with a glob for it."""
    named = tuple(feature.id for feature in FEATURES if path in feature.paths)
    return named or tuple(feature.id for feature in FEATURES if matches(feature.paths, path))


@cache
def owned_modules() -> dict[str, str]:
    """Each fork module's owner, by dotted name."""
    return {
        path.removesuffix(".py").replace("/", ".").removesuffix(".__init__"): owners(path)[0]
        for path in repo_files()
        if path.endswith(".py") and path.startswith("omnigent/") and len(owners(path)) == 1
    }


def present_features(feature_id: str) -> frozenset[str]:
    """*feature_id*, everything it declares and the base: what it may rely on."""
    by_id = {feature.id: feature for feature in FEATURES}
    present = {"infrastructure"}
    pending = [feature_id]
    while pending:
        name = pending.pop()
        present.add(name)
        pending += by_id[name].depends
    return frozenset(present)


def is_fork_module(name: str) -> bool:
    """Whether the fork owns the module *name*; every other ``omnigent`` module is upstream's."""
    return name.startswith("omnigent._fork.") or name in owned_modules()


def imported_names(node: ast.Import | ast.ImportFrom, path: str) -> list[list[str]]:
    """The absolute dotted names one import statement of *path* binds.

    Each entry is one bound name: the module itself for ``import a.b``, and for
    ``from a import b`` both ``a`` and ``a.b``, since ``b`` may be a submodule.
    """
    if isinstance(node, ast.Import):
        return [[alias.name] for alias in node.names]
    base = node.module or ""
    if node.level:
        module = path.removesuffix(".py").replace("/", ".")
        package = module if path.endswith("__init__.py") else module.rpartition(".")[0]
        anchor = package.rsplit(".", node.level - 1)[0]
        base = f"{anchor}.{base}" if base else anchor
    return [[base, f"{base}.{alias.name}"] for alias in node.names]
