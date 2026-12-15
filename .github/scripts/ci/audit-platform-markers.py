"""Audit platform marker ownership against the upstream test sources the fork builds on."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, NamedTuple

FIXTURE_DIRECTORY = Path(__file__).with_name("fixtures")
PROFILES_PATH = Path(__file__).with_name("release-profiles.json")
# The fork pytest plugin that applies markers by node id instead of editing upstream tests.
PLUGIN_PATH = Path("tests/_fork_platform_markers.py")


def fixture_path_for(baseline_sha: str) -> Path:
    """Return the pinned fixture named by the baseline SHA's four-character prefix."""
    return FIXTURE_DIRECTORY / f"platform-markers.{baseline_sha[:4]}.json"


class PlatformMarkerAuditError(RuntimeError):
    """The candidate changed a pinned test owner or its platform markers."""


class UpstreamBaseline(NamedTuple):
    """The upstream commit a checkout builds on and the stable release whose fixture applies.

    The two match for a release profile. A rolling profile follows a newer upstream commit
    and applies the fixture of the release it builds on.
    """

    sha: str
    release_sha: str


def _contains(repository_root: Path, sha: str, head: str) -> bool:
    return (
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", sha, head],
            cwd=repository_root,
            capture_output=True,
        ).returncode
        == 0
    )


def _commit_time(repository_root: Path, sha: str) -> int:
    return int(
        subprocess.check_output(
            ["git", "log", "-1", "--format=%ct", sha], cwd=repository_root, text=True
        )
    )


def _pinned_fixture_exists(sha: str) -> bool:
    path = fixture_path_for(sha)
    return path.is_file() and _read_fixture(path).get("baselineSha") == sha


def upstream_baseline(
    repository_root: Path, head: str = "HEAD", profiles_path: Path = PROFILES_PATH
) -> UpstreamBaseline:
    """Return the newest release profile target that ``head`` contains.

    A target without its own pinned fixture follows upstream from the profile's previous release.
    """
    profiles = json.loads(profiles_path.read_text(encoding="utf-8"))["profiles"]
    contained = [
        profile
        for profile in reversed(profiles)
        if _contains(repository_root, profile["targetStableSHA"], head)
    ]
    if not contained:
        raise PlatformMarkerAuditError("The checkout contains no release profile target.")
    # Release tags sit on bump commits later tags do not contain, so order by commit time: a
    # rolling target listed last can be older than a newer release the checkout also contains.
    newest = max(
        contained, key=lambda profile: _commit_time(repository_root, profile["targetStableSHA"])
    )
    target = newest["targetStableSHA"]
    if _pinned_fixture_exists(target):
        return UpstreamBaseline(target, target)
    return UpstreamBaseline(target, newest["previousStableSHA"])


def _test_functions(tree: ast.AST) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    return {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
    }


def _decorators(tree: ast.AST) -> dict[str, list[str]]:
    return {
        name: [ast.dump(decorator) for decorator in node.decorator_list]
        for name, node in _test_functions(tree).items()
    }


def _snapshot(tree: ast.AST) -> tuple[int, str]:
    serialized = json.dumps(_decorators(tree), sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return len(_test_functions(tree)), hashlib.sha256(serialized).hexdigest()


def _expression(source: str) -> str:
    return ast.dump(ast.parse(source, mode="eval").body)


def plugin_posix_targets(plugin_source: str) -> frozenset[str]:
    """Return the node ids the fork plugin marks ``posix_only`` (``MarkerEntry`` calls)."""
    targets: set[str] = set()
    for node in ast.walk(ast.parse(plugin_source)):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "MarkerEntry"):
            continue
        arguments = [arg.value for arg in node.args[:2] if isinstance(arg, ast.Constant)]
        if len(arguments) == 2 and arguments[1] == "posix_only":
            targets.add(str(arguments[0]))
    return frozenset(targets)


def _expected_additions(
    path: str, name: str, fixture: dict[str, Any], plugin_targets: frozenset[str] = frozenset()
) -> set[str]:
    expected: set[str] = set()
    owned_by_plugin = f"{path}::{name}" in plugin_targets or path in plugin_targets
    if name in fixture.get("expectedPosix", {}).get(path, []) and not owned_by_plugin:
        expected.add(_expression("pytest.mark.posix_only"))
    if name in fixture.get("expectedWindowsMatrix", {}).get(path, []):
        windows_matrix = 'pytest.mark.parametrize("windows", [False, True], ids=["tmux", "psmux"])'
        expected.add(_expression(windows_matrix))
    return expected


def audit_source_pair(
    path: str,
    baseline_source: bytes | str,
    candidate_source: bytes | str,
    fixture: dict[str, Any],
    plugin_targets: frozenset[str] = frozenset(),
) -> int:
    baseline = ast.parse(baseline_source, filename=f"{path} (pinned baseline)")
    candidate = ast.parse(candidate_source, filename=f"{path} (candidate)")
    before = _test_functions(baseline)
    after = _test_functions(candidate)
    missing = before.keys() - after.keys()
    if missing:
        raise PlatformMarkerAuditError(f"{path}: missing test symbols: {sorted(missing)}")

    gateway = fixture.get("gatewayFailure")
    target_gateway = _expression(gateway["target"]) if gateway else None
    portable_gateway = _expression(gateway["portable"]) if gateway else None
    for name in before:
        baseline_marks = {ast.dump(mark) for mark in before[name].decorator_list}
        result_marks = {ast.dump(mark) for mark in after[name].decorator_list}
        if gateway and path == gateway["path"] and name == gateway["test"]:
            if target_gateway not in baseline_marks:
                raise PlatformMarkerAuditError(
                    f"{path}:{name}: pinned gateway parameterization changed"
                )
            if portable_gateway not in result_marks:
                raise PlatformMarkerAuditError(f"{path}:{name}: portable gateway cases changed")
            baseline_marks = (baseline_marks - {target_gateway}) | {portable_gateway}
        if not baseline_marks <= result_marks:
            raise PlatformMarkerAuditError(f"{path}:{name}: lost decorator")
        expected = _expected_additions(path, name, fixture, plugin_targets)
        if result_marks - baseline_marks != expected:
            raise PlatformMarkerAuditError(f"{path}:{name}: unexpected or misplaced decorators")
    return len(before)


def _read_fixture(fixture_path: Path) -> dict[str, Any]:
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    if not isinstance(fixture, dict) or not isinstance(fixture.get("snapshots"), dict):
        raise PlatformMarkerAuditError("Platform marker fixture is malformed.")
    return fixture


def audit_repository(
    repository_root: Path,
    baseline_sha: str,
    fixture_path: Path | None = None,
    release_sha: str | None = None,
) -> list[str]:
    """Audit against ``baseline_sha``; a different ``release_sha`` names the fixture to apply.

    The fixture pins its release's source hashes, so a followed baseline skips that check.
    """
    release_sha = release_sha or baseline_sha
    fixture = _read_fixture(fixture_path or fixture_path_for(release_sha))
    if release_sha != fixture.get("baselineSha"):
        raise PlatformMarkerAuditError(
            "The platform marker baseline SHA does not match the pinned fixture."
        )
    plugin_file = repository_root / PLUGIN_PATH
    plugin_targets = (
        plugin_posix_targets(plugin_file.read_text(encoding="utf-8"))
        if plugin_file.is_file()
        else frozenset()
    )
    results = []
    for path, expected in fixture["snapshots"].items():
        baseline_source = subprocess.check_output(
            ["git", "show", f"{baseline_sha}:{path}"], cwd=repository_root
        )
        baseline_tree = ast.parse(baseline_source, filename=f"{baseline_sha}:{path}")
        if release_sha == baseline_sha and _snapshot(baseline_tree) != (
            expected["testCount"],
            expected["testDecoratorsSha256"],
        ):
            raise PlatformMarkerAuditError(
                f"{path}: pinned baseline no longer matches the fixture."
            )
        candidate_source = (repository_root / path).read_text(encoding="utf-8")
        count = audit_source_pair(path, baseline_source, candidate_source, fixture, plugin_targets)
        results.append(f"{path}: {count} target tests retained; marker owners audited")
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    baseline = parser.add_mutually_exclusive_group(required=True)
    baseline.add_argument("--baseline-sha")
    baseline.add_argument(
        "--from-profiles",
        action="store_true",
        help="use the newest release profile target the checkout contains",
    )
    parser.add_argument("--repository-root", type=Path, default=Path.cwd())
    arguments = parser.parse_args(argv)
    repository_root = arguments.repository_root.resolve()
    try:
        if arguments.from_profiles:
            selected = upstream_baseline(repository_root)
            print(f"Upstream baseline {selected.sha} (fixture {selected.release_sha})")
            results = audit_repository(
                repository_root, selected.sha, release_sha=selected.release_sha
            )
        else:
            results = audit_repository(repository_root, arguments.baseline_sha)
        for result in results:
            print(result)
    except (
        OSError,
        subprocess.CalledProcessError,
        SyntaxError,
        KeyError,
        TypeError,
        ValueError,
    ) as error:
        print(f"Platform marker audit failed: {error}", file=sys.stderr)
        return 1
    except PlatformMarkerAuditError as error:
        print(f"Platform marker audit failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
