"""Run each fork feature's own tests with the features it does not declare absent.

    uv run --no-sync python scripts/fork_feature_tests.py [feature ...]
    uv run --no-sync python scripts/fork_feature_tests.py --list

A test belongs to the feature whose modules it names, else to the one in its file name.
Absent means not loaded: the other features' topics register no patches. Their files
stay importable, since upstream files import some of them directly, and
``tests/test_fork_features.py`` already forbids undeclared imports between features.
Prints one result line per feature; each pytest log goes to ``--logs``. A failure that
``--all-present`` does not reproduce needs a feature that is not declared.
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from importlib.abc import MetaPathFinder
from importlib.machinery import ModuleSpec, PathFinder
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
# Feature ids whose topics load; set for the pytest processes this script starts.
PRESENT_ENV = "FORK_PRESENT_FEATURES"
_BASE = "infrastructure"
_SUMMARY = re.compile(r"(?:\d+ [a-z]+\b.*|no tests ran) in [\d.]+s")
# These check every feature at once, or this script, so they are no feature's own.
_WHOLE_FORK_GUARDS = {
    "tests/test_fork_direct_imports.py",
    "tests/test_fork_feature_tests.py",
    "tests/test_fork_features.py",
    "tests/test_fork_patch_guards.py",
    "tests/test_fork_patch_listing.py",
    "tests/test_fork_server_parts.py",
    "tests/test_fork_upstream_imports.py",
    "tests/test_mux_program_fork.py",
}


class _PresentTopics(MetaPathFinder):
    """Leave the other features' topics out as the patch registry loads."""

    def __init__(self, present: frozenset[str]) -> None:
        self._present = present
        self._absent: set[str] = set()

    def find_spec(
        self,
        name: str,
        path: Sequence[str] | None,
        target: ModuleType | None = None,  # noqa: ARG002
    ) -> ModuleSpec | None:
        if name not in ("omnigent._fork.features", "omnigent._fork.patches"):
            return None
        spec = PathFinder.find_spec(name, path)
        assert spec is not None and spec.loader is not None, name
        run = spec.loader.exec_module

        def exec_module(module: ModuleType) -> None:
            run(module)
            if name.endswith(".features"):
                for topic, owner in list(module.TOPICS.items()):
                    if owner not in self._present:
                        del module.TOPICS[topic]
                        self._absent.add(topic)
                return
            register = module.register
            # A seam can still import an absent feature's topic; its patches stay out.
            module.register = lambda patch: (
                patch if patch.factory.__module__ in self._absent else register(patch)
            )

        spec.loader.exec_module = exec_module
        return spec


if PRESENT_ENV in os.environ and __name__ != "__main__":
    # Loaded as the pytest plugin, before anything imports the package.
    assert "omnigent" not in sys.modules, "omnigent loaded before the feature filter"
    sys.meta_path.insert(0, _PresentTopics(frozenset(os.environ[PRESENT_ENV].split(","))))


def owner_of(path: str, source: str) -> str:
    """The feature a test file belongs to.

    :returns: A feature id, ``"spans: a+b"`` when it names features that do not depend on
        each other, or ``"unassigned"``.
    """
    from tests._helpers.fork_manifest import (
        FEATURES,
        imported_names,
        owned_modules,
        present_features,
    )

    named = {
        name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Import | ast.ImportFrom)
        for bound in imported_names(node, path)
        for name in bound
    }
    named.update(re.findall(r"omnigent(?:\.\w+)+", source))
    owned = owned_modules()
    features = {owned[name] for name in named if name in owned}
    if specific := sorted(features - {_BASE}):
        head = [feature for feature in specific if set(specific) <= present_features(feature)]
        return head[0] if head else "spans: " + "+".join(specific)
    by_name = [feature.id for feature in FEATURES if feature.id in Path(path).stem]
    if by_name:
        return by_name[0]
    return _BASE if features else "unassigned"


def _tests_by_owner() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for file in sorted((ROOT / "tests").rglob("test_*.py")):
        path = file.relative_to(ROOT).as_posix()
        if path.startswith(("tests/e2e", "tests/browser")) or path in _WHOLE_FORK_GUARDS:
            continue
        owner = owner_of(path, file.read_text(encoding="utf-8"))
        # Upstream's own tests name no feature; only report those that are the fork's.
        if owner != "unassigned" or "fork" in file.name:
            found.setdefault(owner, []).append(path)
    return found


def summary_line(output: str, code: int) -> str:
    """Pytest's result line; thread dumps and late logging can follow it."""
    lines = (line.strip("= ") for line in reversed(output.splitlines()))
    found = (line for line in lines if _SUMMARY.match(line))
    return next(found, f"no pytest summary, exit {code}")


def _run(files: list[str], present: frozenset[str], log: Path) -> tuple[int, str]:
    # Settings inherited from a running session change what tests see.
    env = {key: value for key, value in os.environ.items() if not key.startswith("OMNIGENT_")}
    env[PRESENT_ENV] = ",".join(sorted(present))
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(ROOT / "scripts"), env.get("PYTHONPATH")])
    )
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-p",
        "fork_feature_tests",
        "-p",
        "no:cacheprovider",
    ]
    with log.open("w", encoding="utf-8") as output:
        code = subprocess.run(
            [*command, "-n", "4", "-q", "-rfEs", *files],
            cwd=ROOT,
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
            check=False,
        ).returncode
    return code, summary_line(log.read_text(encoding="utf-8", errors="replace"), code)


def main(argv: list[str] | None = None) -> int:
    sys.path.insert(0, str(ROOT))
    from tests._helpers.fork_manifest import FEATURES, present_features

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("features", nargs="*", help="feature ids; all by default")
    parser.add_argument("--list", action="store_true", help="print each feature's test files")
    parser.add_argument("--all-present", action="store_true", help="load every feature")
    parser.add_argument("--logs", type=Path, help="folder for the pytest logs")
    args = parser.parse_args(argv)
    ids = [feature.id for feature in FEATURES]
    if unknown := set(args.features) - set(ids):
        parser.error(f"unknown feature: {', '.join(sorted(unknown))}")
    tests = _tests_by_owner()
    if args.list:
        for owner, files in sorted(tests.items()):
            print(f"{owner}: {len(files)}", *files, sep="\n  ")
        return 0
    logs = args.logs or Path(tempfile.mkdtemp(prefix="fork-feature-tests-"))
    logs.mkdir(parents=True, exist_ok=True)
    print(f"logs: {logs}", flush=True)
    failed = False
    for feature in args.features or ids:
        files = tests.get(feature, [])
        if not files:
            print(f"{feature}: no tests of its own", flush=True)
            continue
        present = frozenset(ids) if args.all_present else present_features(feature)
        code, summary = _run(files, present, logs / f"{feature}.log")
        failed = failed or code != 0
        print(f"{feature}: {len(files)} files, {summary}", flush=True)
    if not args.features:
        for owner, files in sorted(tests.items()):
            if owner not in ids:
                print(f"not run, {owner}: {len(files)} files")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
