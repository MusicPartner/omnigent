"""List each upstream name that fork code imports or a patch reads, and a tree does not define.

Upstream can remove or move such a name in a merge without a conflict, and an import inside
a function body then fails only when it runs. Read statically, so the tree may be another
version of upstream, extracted with ``git archive <revision> omnigent``.

    uv run --no-sync python -m dev.fork.missing_upstream_imports <tree> [<base tree>]

Names the fork adds to upstream files are missing in every upstream tree. Give the version
the fork is based on as the base tree to leave them out. Exits with 1 when a name is missing.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import sys
from collections.abc import Callable, Iterator
from functools import cache
from pathlib import Path

from tests._helpers.fork_manifest import ROOT, imported_names, is_fork_module, owners, repo_files


def _module_scope(module: ast.Module) -> Iterator[ast.AST]:
    """Every node of *module* outside function and class bodies."""
    pending: list[ast.AST] = [module]
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(
            node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda
        ):
            pending.extend(ast.iter_child_nodes(node))


def defined_names(module: ast.Module) -> set[str]:
    """The names another module can import from *module*."""
    names: set[str] = set()
    strings: set[str] = set()
    for node in _module_scope(module):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Import | ast.ImportFrom):
            names.update(alias.asname or alias.name.partition(".")[0] for alias in node.names)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            strings.add(node.value)
    # A module ``__getattr__`` serves names that a module-level table or ``__all__`` lists.
    return names | strings if "__getattr__" in names else names


def upstream_imports(source: str, path: str) -> Iterator[tuple[int, str, str]]:
    """``(line, module, name)`` per upstream import in the file *path*, at any depth."""
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Import | ast.ImportFrom):
            continue
        for module, *full_name in imported_names(node, path):
            if module.partition(".")[0] != "omnigent":
                continue
            if not any(map(is_fork_module, (module, *full_name))):
                yield node.lineno, module, full_name[0].rpartition(".")[2] if full_name else ""


def _names_of(tree: Path) -> Callable[[str], set[str] | None]:
    """Look up what a module of the source tree *tree* defines; ``None`` without the module."""

    @cache
    def names_in(module: str) -> set[str] | None:
        path = tree.joinpath(*module.split("."))
        for source in (path / "__init__.py", path.with_suffix(".py")):
            if source.is_file():
                return defined_names(ast.parse(source.read_text(encoding="utf-8")))
        # A folder without ``__init__.py`` still holds modules.
        return set() if path.is_dir() else None

    return names_in


def module_lookups(source: str) -> dict[str, int]:
    """The line of each ``module.<name>`` that *source* reads and does not set itself."""
    read: dict[str, int] = {}
    written: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "module"
        ):
            if isinstance(node.ctx, ast.Load):
                read.setdefault(node.attr, node.lineno)
            else:
                written.add(node.attr)
    return {name: line for name, line in read.items() if name not in written}


def missing_module_lookups(tree: Path) -> list[str]:
    """One row per ``module.<name>`` in a patch file that none of its target modules defines.

    A patch factory gets its target module and reads upstream's names from it, so a name that
    upstream renames fails only when the patched function runs.
    """
    from omnigent._fork import patches

    patches.install()
    names_in = _names_of(tree)
    targets: dict[str, set[str]] = {}
    for patch in patches.PATCHES:
        factory = getattr(patch.factory, "func", patch.factory)  # behind a ``partial``
        targets.setdefault(factory.__module__, set()).add(patch.module)
    sources = {topic: inspect.getsource(importlib.import_module(topic)) for topic in targets}
    # A patch file can hand its target on to a helper in another one.
    for topic, modules in [(topic, set(modules)) for topic, modules in targets.items()]:
        for node in ast.walk(ast.parse(sources[topic])):
            if isinstance(node, ast.ImportFrom) and node.module in targets:
                targets[node.module] |= modules
    created = {patch.attr for patch in patches.PATCHES if patch.create}
    missing: list[str] = []
    for topic, modules in sorted(targets.items()):
        defined = created.union(*(names_in(module) or () for module in modules))
        for name, line in module_lookups(sources[topic]).items():
            if name not in defined and not name.startswith("__"):
                missing.append(f"{topic}:{line} {' or '.join(sorted(modules))}.{name}")
    return missing


def missing_upstream_imports(tree: Path) -> list[str]:
    """One ``file:line module.name`` row per import that the source tree *tree* cannot serve."""
    names_in = _names_of(tree)
    missing: list[str] = []
    for path in sorted(path for path in repo_files() if path.endswith(".py") and owners(path)):
        source = (ROOT / path).read_text(encoding="utf-8")
        for line, module, name in upstream_imports(source, path):
            names = names_in(module)
            submodule = f"{module}.{name}" if name else module
            if names is None or (name and name not in names and names_in(submodule) is None):
                missing.append(f"{path}:{line} {submodule}")
    return missing


def main(argv: list[str]) -> int:
    tree, *base = map(Path, argv)
    missing = missing_upstream_imports(tree) + missing_module_lookups(tree)
    added_by_fork = (
        {*missing_upstream_imports(base[0]), *missing_module_lookups(base[0])} if base else set()
    )
    gone = [row for row in missing if row not in added_by_fork]
    for row in gone:
        print(row)
    return 1 if gone else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
