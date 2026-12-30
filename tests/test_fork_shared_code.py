"""What several fork features need lives once, in a module that all of them may use."""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterator

from tests._helpers.fork_manifest import ROOT, owned_modules

# Private names that a feature takes from another one: (user, owner, name).
_BORROWED = {
    ("_fork.copilot_native_calls", "inner.copilot_tool_hook", "_KIND_BY_TOOL"),
    ("_fork.copilot_native_calls", "inner.copilot_tool_hook", "_SHELL_TOOLS"),
    ("_fork.copilot_native_hooks", "inner.copilot_tool_hook", "_SHELL_TOOLS"),
    ("_fork.copilot_native_windows", "native.windows_mux_shim", "_ModuleProxy"),
}
# The version of a program comes from ``onboarding/harness_install.py``.
_ASKS_FOR_A_VERSION = {
    # The terminal's own environment can start another version than the host's.
    "_fork.copilot_native_policy",
    "inner.copilot_cli_modes",
}
# ``write_text_atomically`` replaces a file in one step, also while another process reads it.
_REPLACES_A_FILE = {
    "windows_file_locks",
    # These write bytes and could use ``write_bytes_atomically``.
    "_fork.copilot_native_hooks",
    "_fork.project_connection_native",
}
# Not looked at until ``omnigent/_fork/features.py`` gives them an owner.
_WITHOUT_AN_OWNER = (
    "These have no owner in features.py and are not checked: harnesses/copilot_native/{__init__,"
    "bridge,forwarder,hook,main}.py, inner/copilot_native_executor.py, "
    "inner/copilot_native_harness.py"
)
# Private names taken from another module of the same feature; lower it when some go.
_PRIVATE_NAMES_WITHIN_A_FEATURE = 91


def _nodes() -> Iterator[tuple[str, ast.AST]]:
    for module in owned_modules():
        path = ROOT / f"{module.replace('.', '/')}.py"
        if not path.is_file():
            path = path.with_suffix("") / "__init__.py"
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            yield module, node


def _private_uses() -> Iterator[tuple[str, str, str]]:
    """Each ``module._name`` of another fork module: (user, owner, name)."""
    owned = owned_modules()
    names: dict[str, dict[str, str]] = {}
    uses: list[tuple[str, str, str]] = []
    for module, node in _nodes():
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.setdefault(module, {})[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                full = f"{node.module}.{alias.name}"
                names.setdefault(module, {})[alias.asname or alias.name] = full
        elif isinstance(node, ast.Attribute) and re.match(r"_(?!_)", node.attr):
            uses.append((module, ast.unparse(node.value), node.attr))
    for module, value, name in uses:
        owner = names.get(module, {}).get(value)
        if owner in owned and owner != module:
            yield module, owner, name


def _modules_with(found: Callable[[ast.AST], bool]) -> set[str]:
    return {module.removeprefix("omnigent.") for module, node in _nodes() if found(node)}


def _private_imports() -> Iterator[tuple[str, str, str]]:
    """Each private name that a fork module takes from another one: (user, owner, name)."""
    owned = owned_modules()
    for module, node in _nodes():
        if isinstance(node, ast.ImportFrom) and node.module in owned and node.module != module:
            for alias in node.names:
                if alias.name.startswith("_"):
                    yield module, node.module, alias.name


def test_no_feature_takes_a_private_name_from_another() -> None:
    owned = owned_modules()
    borrowed = {
        (user.removeprefix("omnigent."), owner.removeprefix("omnigent."), name)
        for user, owner, name in (*_private_imports(), *_private_uses())
        if owned[user] != owned[owner]
    }
    assert borrowed == _BORROWED, (
        f"make the name public, or move it to a shared module. {_WITHOUT_AN_OWNER}"
    )


def test_modules_of_a_feature_share_no_more_private_names() -> None:
    owned = owned_modules()
    shared = [row for row in _private_imports() if owned[row[0]] == owned[row[1]]]
    assert len(shared) <= _PRIVATE_NAMES_WITHIN_A_FEATURE


def test_the_version_of_a_program_is_asked_in_one_place() -> None:
    def asks(node: ast.AST) -> bool:
        return isinstance(node, ast.List) and any(
            isinstance(item, ast.Constant) and item.value == "--version" for item in node.elts
        )

    assert _modules_with(asks) == _ASKS_FOR_A_VERSION, _WITHOUT_AN_OWNER


def test_a_file_is_replaced_in_one_place() -> None:
    def replaces(node: ast.AST) -> bool:
        if isinstance(node, ast.ImportFrom):
            taken = {(node.module, alias.name) for alias in node.names}
            return bool(taken & {("os", "replace"), ("shutil", "move")})
        return isinstance(node, ast.Attribute) and ast.unparse(node) in (
            "os.replace",
            "shutil.move",
        )

    assert _modules_with(replaces) == _REPLACES_A_FILE, _WITHOUT_AN_OWNER
