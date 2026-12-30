"""What several fork features need lives once, in a module that all of them may use."""

from __future__ import annotations

import ast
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
    # These copy a file or write bytes; the last one could use the function.
    "_fork.copilot_native_hooks",
    "_fork.project_connection_native",
    "inner.codex_windows",
    "inner.codex_windows_mcp_login",
}
# Private names taken from another module of the same feature; lower it when some go.
_PRIVATE_NAMES_WITHIN_A_FEATURE = 79


def _nodes() -> Iterator[tuple[str, ast.AST]]:
    for module in owned_modules():
        path = ROOT / f"{module.replace('.', '/')}.py"
        if not path.is_file():
            path = path.with_suffix("") / "__init__.py"
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            yield module, node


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
        for user, owner, name in _private_imports()
        if owned[user] != owned[owner]
    }
    assert borrowed == _BORROWED, "make the name public, or move it to a shared module"


def test_modules_of_a_feature_share_no_more_private_names() -> None:
    owned = owned_modules()
    shared = [row for row in _private_imports() if owned[row[0]] == owned[row[1]]]
    assert len(shared) <= _PRIVATE_NAMES_WITHIN_A_FEATURE


def test_the_version_of_a_program_is_asked_in_one_place() -> None:
    def asks(node: ast.AST) -> bool:
        return isinstance(node, ast.List) and any(
            isinstance(item, ast.Constant) and item.value == "--version" for item in node.elts
        )

    assert _modules_with(asks) == _ASKS_FOR_A_VERSION


def test_a_file_is_replaced_in_one_place() -> None:
    def replaces(node: ast.AST) -> bool:
        return isinstance(node, ast.Attribute) and ast.unparse(node) == "os.replace"

    assert _modules_with(replaces) == _REPLACES_A_FILE
