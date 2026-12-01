"""Compare baseline and candidate contract node ids, allowing only pinned expansions.

An upstream release can parametrize a contract test that the baseline collected
as one node. A fixture named for the target release SHA may declare such an
expansion; every replacement must be a parametrized id of the same test, so a
test can never be renamed, removed or substituted through this file.
"""

from __future__ import annotations

import argparse
import difflib
import json
import sys
from pathlib import Path
from typing import Any

FIXTURE_DIRECTORY = Path(__file__).with_name("fixtures")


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
    expansions = fixture.get("expansions")
    if not isinstance(expansions, dict) or not expansions:
        raise ContractNodeError("The contract node fixture has no expansions.")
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
    if expected != candidate:
        diff = "\n".join(
            difflib.unified_diff(expected, candidate, "expected", "candidate", lineterm="")
        )
        raise ContractNodeError(f"Contract nodes differ:\n{diff}")
    return len(candidate)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--target-sha")
    arguments = parser.parse_args(argv)
    try:
        count = compare(arguments.baseline, arguments.candidate, arguments.target_sha)
    except (OSError, ValueError, ContractNodeError) as error:
        print(f"Contract node comparison failed: {error}", file=sys.stderr)
        return 1
    print(f"{count} candidate contract nodes match the baseline and declared expansions")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
