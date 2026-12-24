"""Compare baseline and candidate contract node ids, allowing only pinned changes.

An upstream release can parametrize a contract test that the baseline collected
as one node. A fixture named for the target release SHA may declare such an
expansion; every replacement must be a parametrized id of the same test. The fork
can also move its own tests out of upstream files: a declared move gives one
baseline id its one candidate id, so a test can never disappear through this file.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path
from typing import Any

FIXTURE_DIRECTORY = Path(__file__).with_name("fixtures")
NODE_PATTERN = r"tests/[\w/]+\.py::\w+(\[[\w-]+\])?"


class ContractNodeError(RuntimeError):
    """The candidate collected a different contract node set."""


def fixture_path_for(target_sha: str) -> Path:
    """Return the pinned fixture named by the target SHA's four-character prefix."""
    return FIXTURE_DIRECTORY / f"contract-nodes.{target_sha[:4]}.json"


def _read_nodes(path: Path) -> list[str]:
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _validated_expansions(fixture: dict[str, Any], target_sha: str) -> dict[str, list[str]]:
    if fixture.get("targetSha") != target_sha:
        raise ContractNodeError("The contract node fixture does not match the target SHA.")
    expansions = fixture.get("expansions", {})
    if not isinstance(expansions, dict) or not (expansions or fixture.get("moves")):
        raise ContractNodeError("The contract node fixture declares no change.")
    for node, replacements in expansions.items():
        if not isinstance(replacements, list) or len(replacements) < 2:
            raise ContractNodeError(f"{node}: an expansion needs at least two ids.")
        if len(set(replacements)) != len(replacements):
            raise ContractNodeError(f"{node}: duplicate expansion ids.")
        for replacement in replacements:
            if (
                not isinstance(replacement, str)
                or not replacement.startswith(f"{node}[")
                or not replacement.endswith("]")
            ):
                raise ContractNodeError(f"{node}: {replacement!r} is not a parametrized id.")
    return expansions


def _validated_moves(fixture: dict[str, Any], target_sha: str) -> dict[str, str]:
    if fixture.get("targetSha") != target_sha:
        raise ContractNodeError("The contract node fixture does not match the target SHA.")
    moves = fixture.get("moves", {})
    if not isinstance(moves, dict):
        raise ContractNodeError("The contract node moves must map old ids to new ids.")
    for node in [*moves, *moves.values()]:
        if not isinstance(node, str) or not re.fullmatch(NODE_PATTERN, node):
            raise ContractNodeError(f"{node!r} is not a contract node id.")
    return moves


def moved_nodes(nodes: list[str], moves: dict[str, str]) -> list[str]:
    """Give each moved test its new id; a move of a whole test keeps the parameters."""
    unused = set(moves)
    moved = []
    for node in nodes:
        test, bracket, parameters = node.partition("[")
        key = node if node in moves else test
        unused.discard(key)
        moved.append(
            moves[node] if node in moves else moves.get(test, test) + bracket + parameters
        )
    if unused:
        raise ContractNodeError(f"Declared moves are not baseline nodes: {sorted(unused)}")
    if len(set(moved)) != len(moved):
        raise ContractNodeError("Two baseline nodes move to the same candidate node.")
    return moved


def candidate_targets(targets: list[str], fixture: dict[str, Any], target_sha: str) -> list[str]:
    """Return the pytest targets that select the contract tests in the candidate."""
    moves = _validated_moves(fixture, target_sha)
    selected = [moves.get(target, target) for target in targets]
    for node in moves.values():
        if node not in selected and node.partition("[")[0] not in selected:
            selected.append(node)
    return selected


def expected_candidate_nodes(baseline: list[str], expansions: dict[str, list[str]]) -> list[str]:
    """Apply declared expansions in place; each declared node must be in the baseline."""
    missing = sorted(set(expansions) - set(baseline))
    if missing:
        raise ContractNodeError(f"Declared expansions are not baseline nodes: {missing}")
    expected: list[str] = []
    for node in baseline:
        expected.extend(expansions.get(node, [node]))
    return expected


def compare(
    baseline_path: Path,
    candidate_path: Path,
    target_sha: str | None = None,
    fixture_path: Path | None = None,
) -> int:
    baseline = _read_nodes(baseline_path)
    candidate = _read_nodes(candidate_path)
    expected = baseline
    if target_sha is not None:
        path = fixture_path or fixture_path_for(target_sha)
        fixture = json.loads(path.read_text(encoding="utf-8"))
        expected = expected_candidate_nodes(baseline, _validated_expansions(fixture, target_sha))
        moves = _validated_moves(fixture, target_sha)
        if moves:
            # A moved test is collected with its new file, so the order may differ.
            expected = sorted(moved_nodes(expected, moves))
            candidate = sorted(candidate)
    if expected != candidate:
        diff = "\n".join(
            difflib.unified_diff(expected, candidate, "expected", "candidate", lineterm="")
        )
        raise ContractNodeError(f"Contract nodes differ:\n{diff}")
    return len(candidate)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--target-sha")
    parser.add_argument("--print-targets", help="print these pytest targets after the moves")
    arguments = parser.parse_args(argv)
    try:
        if arguments.print_targets:
            fixture = json.loads(
                fixture_path_for(arguments.target_sha or "").read_text(encoding="utf-8")
            )
            targets = arguments.print_targets.split()
            print(" ".join(candidate_targets(targets, fixture, arguments.target_sha)))
            return 0
        if arguments.baseline is None or arguments.candidate is None:
            parser.error("--baseline and --candidate are required")
        count = compare(arguments.baseline, arguments.candidate, arguments.target_sha)
    except (OSError, ValueError, ContractNodeError) as error:
        print(f"Contract node comparison failed: {error}", file=sys.stderr)
        return 1
    print(f"{count} candidate contract nodes match the baseline and declared changes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
