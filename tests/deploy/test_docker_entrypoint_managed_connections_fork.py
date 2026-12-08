"""The Docker entrypoint wires managed connections like ``omnigent server`` does."""

from __future__ import annotations

import ast
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _create_app_keywords(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "create_app"
        ):
            return {keyword.arg for keyword in node.keywords if keyword.arg}
    raise AssertionError(f"no create_app call in {path}")


def test_docker_entrypoint_passes_managed_connections() -> None:
    # A Docker deployment starts through the entrypoint, not `omnigent server`; without
    # this argument the managed-connection routes and the local key file never appear.
    keywords = _create_app_keywords(_REPO_ROOT / "deploy" / "docker" / "entrypoint.py")
    assert "managed_connections" in keywords


def test_docker_entrypoint_builds_managed_connections_from_the_database_url() -> None:
    source = (_REPO_ROOT / "deploy" / "docker" / "entrypoint.py").read_text(encoding="utf-8")
    assert "build_managed_connections(database_url)" in source
