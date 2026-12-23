"""Guards for the fork feature manifest in ``omnigent/_fork/features.py``."""

from __future__ import annotations

import ast
import collections
import graphlib
import json
import os
import re
import subprocess
import sys
from functools import cache
from pathlib import Path

import pytest

from omnigent._fork import patches
from omnigent._fork.features import FEATURES, MIXED_TOPICS, ForkFeature
from omnigent.server.feature_flags import Feature

_ROOT = Path(__file__).resolve().parents[1]
_SCAN_DIRS = ("omnigent", "web/src", "dev/fork", "dev/windows_launcher")
_SKIPPED_DIRS = {"__pycache__", "node_modules"}
_FORK_OWNED_PYTHON = (
    "omnigent/_fork/*.py",
    "omnigent/_fork/*/*.py",
    "omnigent/**/windows_*.py",
    "omnigent/**/*_windows.py",
    "omnigent/**/*_windows_*.py",
    "omnigent/**/fork_*.py",
)
_BASE_FEATURE = "infrastructure"
_FEATURE_IDS = {feature.id for feature in FEATURES}


@cache
def _glob_regex(pattern: str) -> re.Pattern[str]:
    """``**/`` spans any number of directories, ``*`` stays inside one path segment."""
    parts = re.split(r"(\*\*/|\*)", pattern)
    body = "".join({"**/": "(?:.*/)?", "*": "[^/]*"}.get(part, re.escape(part)) for part in parts)
    return re.compile(body + r"\Z")


def _matches(patterns: tuple[str, ...], path: str) -> bool:
    return any(_glob_regex(pattern).match(path) for pattern in patterns)


@cache
def _repo_files() -> tuple[str, ...]:
    found: list[str] = []
    for scan_dir in _SCAN_DIRS:
        for directory, subdirectories, names in os.walk(_ROOT / scan_dir):
            subdirectories[:] = [d for d in subdirectories if d not in _SKIPPED_DIRS]
            found += [
                (Path(directory) / name).relative_to(_ROOT).as_posix()
                for name in names
                if not name.endswith(".pyc")
            ]
    return tuple(found)


@cache
def _owners(path: str) -> tuple[str, ...]:
    """The features that name *path* in full, else those with a glob for it."""
    named = tuple(feature.id for feature in FEATURES if path in feature.paths)
    return named or tuple(feature.id for feature in FEATURES if _matches(feature.paths, path))


def _topic_path(topic: str) -> str:
    return topic.replace(".", "/") + ".py"


def test_feature_ids_are_unique() -> None:
    assert len(_FEATURE_IDS) == len(FEATURES)


def test_every_topic_is_owned_by_exactly_one_feature() -> None:
    owners = collections.defaultdict(list)
    for feature in FEATURES:
        for topic in feature.topics:
            owners[topic].append(feature.id)
    assert set(owners) == set(patches._TOPICS)
    assert {topic: ids for topic, ids in owners.items() if len(ids) > 1} == {}


@pytest.mark.parametrize("feature", FEATURES, ids=lambda feature: feature.id)
def test_topic_files_are_matched_by_their_feature_only(feature: ForkFeature) -> None:
    other = {topic: _owners(_topic_path(topic)) for topic in feature.topics}
    assert {topic: o for topic, o in other.items() if o != (feature.id,)} == {}


def test_mixed_topics_name_features_other_than_the_owner() -> None:
    owner = {topic: feature.id for feature in FEATURES for topic in feature.topics}
    for topic, served in MIXED_TOPICS.items():
        assert topic in owner, topic
        assert served
        assert set(served) <= _FEATURE_IDS - {owner[topic]}, topic


def test_flags_exist_in_the_feature_flag_registry() -> None:
    known = {flag.value for flag in Feature}
    assert {flag for feature in FEATURES for flag in feature.flags} <= known


def test_depends_names_features_and_is_acyclic() -> None:
    graph = {feature.id: set(feature.depends) for feature in FEATURES}
    assert {name for names in graph.values() for name in names} <= _FEATURE_IDS
    graphlib.TopologicalSorter(graph).prepare()


@pytest.mark.parametrize("feature", FEATURES, ids=lambda feature: feature.id)
def test_every_path_pattern_matches_a_file(feature: ForkFeature) -> None:
    files = _repo_files()
    stale = [p for p in feature.paths if not any(_glob_regex(p).match(f) for f in files)]
    assert stale == []


def test_fork_owned_python_files_have_exactly_one_owner() -> None:
    fork_files = [
        p for p in _repo_files() if p.endswith(".py") and _matches(_FORK_OWNED_PYTHON, p)
    ]
    assert fork_files
    assert {p: _owners(p) for p in fork_files if len(_owners(p)) != 1} == {}


def test_glob_regex_separates_segments_from_directories() -> None:
    assert _matches(("omnigent/**/windows_*.py",), "omnigent/windows_text.py")
    assert _matches(("omnigent/**/windows_*.py",), "omnigent/host/windows_service.py")
    assert not _matches(("omnigent/*/windows_*.py",), "omnigent/a/b/windows_x.py")
    assert not _matches(("omnigent/_fork/*.py",), "omnigent/_fork/central_settings/host.py")


def _imported_names(path: str) -> set[str]:
    """Absolute dotted names a file imports; a ``from`` import also yields ``package.name``."""
    module = path.removesuffix(".py").replace("/", ".")
    package = module if path.endswith("__init__.py") else module.rpartition(".")[0]
    names: set[str] = set()
    for node in ast.walk(ast.parse((_ROOT / path).read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                anchor = package.rsplit(".", node.level - 1)[0]
                base = f"{anchor}.{base}" if base else anchor
            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names)
    return names


def _cross_feature_edges(
    owned: dict[str, str],
    imports: dict[str, set[str]],
    depends: dict[str, tuple[str, ...]],
) -> dict[tuple[str, str], list[tuple[str, str]]]:
    """Import edges between owned modules that the importer's ``depends`` does not allow."""
    edges: dict[tuple[str, str], set[tuple[str, str]]] = collections.defaultdict(set)
    for module, imported_names in imports.items():
        source = owned[module]
        for imported in imported_names:
            target = owned.get(imported)
            if target is not None and target not in {source, _BASE_FEATURE, *depends[source]}:
                edges[(source, target)].add((module, imported))
    return {pair: sorted(found) for pair, found in sorted(edges.items())}


def test_import_edges_are_flagged_unless_declared() -> None:
    owned = {"pkg.a": "windows", "pkg.b": "copilot", "pkg.c": "windows", "pkg.base": _BASE_FEATURE}
    imports = {"pkg.a": {"pkg.b", "pkg.c", "pkg.base", "os"}, "pkg.b": set(), "pkg.c": set()}
    depends: dict[str, tuple[str, ...]] = {"windows": (), "copilot": ()}
    assert _cross_feature_edges(owned, imports, depends) == {
        ("windows", "copilot"): [("pkg.a", "pkg.b")]
    }
    assert _cross_feature_edges(owned, imports, {**depends, "windows": ("copilot",)}) == {}


def test_imported_names_resolve_relative_imports(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "pkg" / "sub").mkdir(parents=True)
    (tmp_path / "pkg" / "sub" / "mod.py").write_text(
        "from . import sibling\nfrom ..other import thing\nimport os\n"
    )
    monkeypatch.setattr(f"{__name__}._ROOT", tmp_path)
    assert {"pkg.sub.sibling", "pkg.other.thing", "os"} <= _imported_names("pkg/sub/mod.py")


@cache
def _owned_modules() -> dict[str, str]:
    """Each fork module's owner, by dotted name."""
    return {
        path.removesuffix(".py").replace("/", ".").removesuffix(".__init__"): _owners(path)[0]
        for path in _repo_files()
        if path.endswith(".py") and path.startswith("omnigent/") and len(_owners(path)) == 1
    }


@cache
def _import_edges() -> dict[tuple[str, str], list[tuple[str, str]]]:
    """Every import between features, lazy and type-checking ones included."""
    owned = _owned_modules()
    imports = {}
    for module in owned:
        path = module.replace(".", "/")
        path += ".py" if (_ROOT / f"{path}.py").is_file() else "/__init__.py"
        imports[module] = _imported_names(path)
    return _cross_feature_edges(owned, imports, {feature.id: () for feature in FEATURES})


def test_features_import_exactly_what_they_declare() -> None:
    """With the acyclic ``depends`` this also means that no two features import each other."""
    declared = {(feature.id, name) for feature in FEATURES for name in feature.depends}
    undeclared = {pair: found for pair, found in _import_edges().items() if pair not in declared}
    assert undeclared == {}, (
        "a feature imports one it does not declare; register with the shared step or add a "
        "patch layer, or declare the dependency when it is one-way"
    )
    assert declared - _import_edges().keys() == set(), "declared but never imported"


def test_the_base_and_the_settings_framework_import_no_feature() -> None:
    """Features register with them, so either can be proposed upstream on its own."""
    depends = {feature.id: feature.depends for feature in FEATURES}
    assert depends[_BASE_FEATURE] == depends["central_settings"] == ()


# ``import omnigent`` loads every topic, so the package is a bare stand-in here.
_LOAD_TOPICS = """
import json, sys, types

package = types.ModuleType("omnigent")
package.__path__ = ["omnigent"]
sys.modules["omnigent"] = package
wanted = json.load(sys.stdin)


class Absent:
    def find_spec(self, name, path=None, target=None):
        if name in wanted["absent"]:
            raise ImportError(f"{name} belongs to a feature that is not declared")


sys.meta_path.insert(0, Absent())
from omnigent._fork import patches

patches._TOPICS = wanted["topics"]
patches._load_topics()
print(len(patches.PATCHES))
"""


@pytest.mark.parametrize("feature", FEATURES, ids=lambda feature: feature.id)
def test_a_feature_loads_with_only_its_declared_dependencies(feature: ForkFeature) -> None:
    by_id = {each.id: each for each in FEATURES}
    present = {_BASE_FEATURE}
    pending = [feature.id]
    while pending:
        name = pending.pop()
        present.add(name)
        pending += by_id[name].depends
    topics = {topic for name in present for topic in by_id[name].topics}
    wanted = {
        "topics": [topic for topic in patches._TOPICS if topic in topics],
        "absent": [module for module, owner in _owned_modules().items() if owner not in present],
    }
    result = subprocess.run(
        [sys.executable, "-c", _LOAD_TOPICS],
        input=json.dumps(wanted),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        cwd=_ROOT,
    )
    assert result.returncode == 0, result.stderr
    assert int(result.stdout) > 0
