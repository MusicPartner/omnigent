"""Independent contracts for fork release workflow helper extraction."""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import re
import subprocess
import zipfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CI = ROOT / ".github" / "scripts" / "ci"
AUDIT_PATH = CI / "audit-platform-markers.py"
AUDIT_FIXTURE = CI / "fixtures" / "platform-markers.bfd8.json"
AUDIT = importlib.util.spec_from_file_location("audit_platform_markers", AUDIT_PATH)
assert AUDIT is not None and AUDIT.loader is not None
_audit = importlib.util.module_from_spec(AUDIT)
AUDIT.loader.exec_module(_audit)
WINDOWS_FIXTURE = CI / "fixtures" / "windows-bundle.e1714.json"
RELEASE_INPUT_FIXTURE = CI / "fixtures" / "release-inputs.e1714.json"
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "fork-release-ci.yml"
E1714_SHA = "e1714c416d2608f7bfd5bf4ea93ee81b108d7311"
V023_BRANCH = "windows-parity/v0.23-integration"
V023_MARKER_BASELINE = "033963227a3b54803ae00c5ef0f0f6fe97f5549d"
V023_ISOLATION_SOURCE = "06b3c4e2d816e2609a746ad51f816c3ae486a7b5"
V024_BRANCH = "windows-parity/v0.24-integration"
V024_MARKER_BASELINE = "0814a5599d516862ab6e1bfd5e5c09a31f76c559"
V024_ISOLATION_SOURCE = "5a14531b226016f0dcaaf5d07593b85a9d0481f0"
V025_BRANCH = "windows-parity/v0.25-integration"
V025_MARKER_BASELINE = "19841e21189790ff0b3608f6c4d9d3366e3be7ee"
V025_ISOLATION_SOURCE = "00e7d36899c59a894a68f3b99f0da2910c546ed9"
V026_BRANCH = "windows-parity/v0.26-integration"
V026_MARKER_BASELINE = "b966114f344ebe80bc5d5315fbd42f97a2571905"
V026_ISOLATION_SOURCE = "55e6bd28a0e135fcf63a9b2bef6f095103022745"
RUNNER_PINS = {"ubuntu-latest": "ubuntu-24.04", "windows-latest": "windows-2025"}
# The one branch rule every fork gate uses; it also holds on pull requests (base branch).
BRANCH_GATE = "startsWith(github.base_ref || github.ref_name, 'windows-parity/')"
_ISOLATION_GATE = "github.ref == 'refs/heads/windows-parity/v0.20-isolation-p3-p5'"
_OLD_REF_GATE = re.compile(r"github\.ref == '[^']+'(?: \|\| github\.ref == '[^']+')*")


def _normalize_workflow(value):
    """Map the runner-image pins and fold every branch gate into one canonical clause.

    The immutable e1714 workflow gates on exact refs; the fork gates on the shared prefix rule.
    """
    if isinstance(value, dict):
        return {key: _normalize_workflow(item) for key, item in value.items()}
    if isinstance(value, list):
        return [
            _normalize_workflow(item)
            for item in value
            if item not in (V023_BRANCH, V024_BRANCH, V025_BRANCH, V026_BRANCH)
        ]
    if isinstance(value, str):
        value = RUNNER_PINS.get(value, value).replace(BRANCH_GATE, _ISOLATION_GATE)
        value = _OLD_REF_GATE.sub(_ISOLATION_GATE, value)
        value = re.sub(r"\((github\.ref == '[^']+')\)", r"\1", value)
        value = value.replace('"$RELEASE_REF"', '"$GITHUB_REF"')
        for label, pin in RUNNER_PINS.items():
            value = value.replace(f"'{label}'", f"'{pin}'")
    return value


def _load_workflow(text: str | None = None):
    source = WORKFLOW_PATH.read_text(encoding="utf-8") if text is None else text
    return _normalize_workflow(yaml.load(source, Loader=yaml.BaseLoader))


def _load_script(name: str, filename: str):
    specification = importlib.util.spec_from_file_location(name, CI / filename)
    assert specification is not None and specification.loader is not None
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


_wheel_verifier = _load_script("verify_windows_wheel", "verify-windows-wheel.py")
_bundle_assembler = _load_script("assemble_windows_bundle", "assemble-windows-bundle.py")


def _fixture_contract() -> dict:
    return json.loads(AUDIT_FIXTURE.read_text(encoding="utf-8"))


def test_pinned_bfd8_fixture_matches_immutable_git_source_symbols_and_decorators() -> None:
    fixture = _fixture_contract()
    assert fixture["baselineSha"] == "bfd8ab5624e34aa72c01fb451e11c2a0e1aae3ee"
    for path, expected in fixture["snapshots"].items():
        source = subprocess.check_output(
            ["git", "show", f"{fixture['baselineSha']}:{path}"], cwd=ROOT
        )
        tree = ast.parse(source, filename=path)
        actual = _audit._snapshot(tree)
        assert actual == (expected["testCount"], expected["testDecoratorsSha256"]), path


def test_windows_status_fallback_gate_runs_after_psmux_installation() -> None:
    workflow = _load_workflow()
    steps = workflow["jobs"]["windows-native"]["steps"]
    names = [step["name"] for step in steps]
    gate_name = "Verify real Windows status fallback after psmux installation"
    assert names.index("Install psmux") < names.index(gate_name)
    gate = steps[names.index(gate_name)]
    assert "continue-on-error" not in gate
    assert "test_windows_claude_role_launch_uses_supported_status_fallback" in gate["run"]
    assert "--reruns 0" in gate["run"] and "-n 0" in gate["run"]
    assert "--junitxml=windows-status-fallback.xml" in gate["run"]
    assert gate["shell"] == "pwsh"
    assert "SelectNodes('//testcase').Count -ne 3" in gate["run"]
    assert "SelectNodes('//skipped | //failure | //error').Count -ne 0" in gate["run"]
    upload = steps[names.index("Upload real Windows status fallback evidence")]
    assert upload["if"] == "always()"
    assert upload["with"]["path"] == "windows-status-fallback.xml"
    assert upload["with"]["if-no-files-found"] == "error"


def test_candidate_retains_pinned_symbols_and_approved_platform_decorators() -> None:
    baseline = _audit.upstream_baseline(ROOT)
    results = _audit.audit_repository(ROOT, baseline.sha, release_sha=baseline.release_sha)
    assert len(results) == 5
    assert all("target tests retained" in result for result in results)


def _profile(profile_id: str) -> dict:
    profiles = json.loads((CI / "release-profiles.json").read_text(encoding="utf-8"))
    return next(item for item in profiles["profiles"] if item["id"] == profile_id)


def test_upstream_baseline_is_the_newest_profile_target_the_checkout_contains() -> None:
    # Release targets keep their pinned fixtures even when a newer rolling profile exists.
    for release in (V024_MARKER_BASELINE, V025_MARKER_BASELINE, V026_MARKER_BASELINE):
        assert _audit.upstream_baseline(ROOT, head=release) == _audit.UpstreamBaseline(
            release, release
        )
    # The rolling target has no fixture of its own, so it applies the v0.25 one.
    rolling = _profile("rolling-upstream")
    assert rolling["previousStableSHA"] == V025_MARKER_BASELINE
    assert _audit.upstream_baseline(
        ROOT, head=rolling["targetStableSHA"]
    ) == _audit.UpstreamBaseline(rolling["targetStableSHA"], V025_MARKER_BASELINE)


@pytest.mark.parametrize(
    ("baseline", "fixture_name", "other_fixture"),
    [
        pytest.param(V023_MARKER_BASELINE, "platform-markers.0339.json", "0814", id="v0.23"),
        pytest.param(V024_MARKER_BASELINE, "platform-markers.0814.json", "0339", id="v0.24"),
        pytest.param(V025_MARKER_BASELINE, "platform-markers.1984.json", "0339", id="v0.25"),
        pytest.param(V026_MARKER_BASELINE, "platform-markers.b966.json", "1984", id="v0.26"),
    ],
)
def test_audit_selects_the_fixture_matching_each_baseline_sha(
    baseline: str, fixture_name: str, other_fixture: str
) -> None:
    assert _audit.fixture_path_for("bfd8ab5624e34aa72c01fb451e11c2a0e1aae3ee") == AUDIT_FIXTURE
    fixture_path = _audit.fixture_path_for(baseline)
    assert fixture_path.name == fixture_name
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    assert fixture["baselineSha"] == baseline
    for path, expected in fixture["snapshots"].items():
        source = subprocess.check_output(["git", "show", f"{baseline}:{path}"], cwd=ROOT)
        actual = _audit._snapshot(ast.parse(source, filename=path))
        assert actual == (expected["testCount"], expected["testDecoratorsSha256"]), path
    other = CI / "fixtures" / f"platform-markers.{other_fixture}.json"
    with pytest.raises(_audit.PlatformMarkerAuditError, match="does not match the pinned fixture"):
        _audit.audit_repository(ROOT, baseline, other)


def _assert_gates_use_the_branch_rule(raw: dict) -> None:
    """No gate compares ``github.ref`` (false on pull requests); the shared rule is used."""
    gated = 0
    for job_name, job in raw["jobs"].items():
        conditions = [(job_name, job.get("if", ""))]
        conditions += [(step.get("name"), step.get("if", "")) for step in job["steps"]]
        for name, condition in conditions:
            assert "github.ref ==" not in condition, (job_name, name)
            gated += BRANCH_GATE in condition
    assert gated == 14


def test_v023_profile_inputs_and_gates_mirror_the_isolation_branch() -> None:
    manifest = json.loads((CI / "release-inputs.json").read_text(encoding="utf-8"))
    assert manifest["V023_ISOLATION_SOURCE_SHA"] == V023_ISOLATION_SOURCE
    assert manifest["V023_PLATFORM_MARKER_BASELINE_SHA"] == V023_MARKER_BASELINE
    profiles = json.loads((CI / "release-profiles.json").read_text(encoding="utf-8"))
    profile = next(item for item in profiles["profiles"] if item["id"] == "v0.23-integration")
    assert profile == {
        "id": "v0.23-integration",
        "ref": f"refs/heads/{V023_BRANCH}",
        "previousStableSHA": "bfd8ab5624e34aa72c01fb451e11c2a0e1aae3ee",
        "targetStableSHA": V023_MARKER_BASELINE,
        "baselineInput": "V023_ISOLATION_SOURCE_SHA",
        "verificationMode": "ancestor",
    }

    raw = yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    # Fork validation runs by manual dispatch only, never on push.
    assert "push" not in raw["on"]
    assert "workflow_dispatch" in raw["on"]
    _assert_gates_use_the_branch_rule(raw)
    audit_step = next(
        step
        for step in raw["jobs"]["terminal-preparation-contracts"]["steps"]
        if step.get("name") == "Audit reconciled test symbols and platform marker owners"
    )
    assert 'marker_baseline="$V023_PLATFORM_MARKER_BASELINE_SHA"' in audit_step["run"]
    assert 'marker_baseline="$PLATFORM_MARKER_BASELINE_SHA"' in audit_step["run"]
    node_step = next(
        step
        for step in raw["jobs"]["terminal-preparation-contracts"]["steps"]
        if step.get("name") == "Verify the same contract nodes"
    )
    # Other profiles keep the exact diff; only v0.23 and v0.26 have pinned changes.
    assert (
        "git diff --no-index --exit-code baseline-nodes.txt candidate-nodes.txt"
        in (node_step["run"])
    )
    assert (
        "compare-contract-nodes.py --baseline baseline-nodes.txt --candidate candidate-nodes.txt"
        ' --target-sha "$V023_PLATFORM_MARKER_BASELINE_SHA"'
    ) in node_step["run"]


def test_v024_profile_inputs_and_gates_mirror_the_v023_branch() -> None:
    manifest = json.loads((CI / "release-inputs.json").read_text(encoding="utf-8"))
    assert manifest["V024_ISOLATION_SOURCE_SHA"] == V024_ISOLATION_SOURCE
    assert manifest["V024_PLATFORM_MARKER_BASELINE_SHA"] == V024_MARKER_BASELINE
    profiles = json.loads((CI / "release-profiles.json").read_text(encoding="utf-8"))
    profile = next(item for item in profiles["profiles"] if item["id"] == "v0.24-integration")
    assert profile == {
        "id": "v0.24-integration",
        "ref": f"refs/heads/{V024_BRANCH}",
        "previousStableSHA": V023_MARKER_BASELINE,
        "targetStableSHA": V024_MARKER_BASELINE,
        "baselineInput": "V024_ISOLATION_SOURCE_SHA",
        "verificationMode": "ancestor",
    }

    raw = yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert "push" not in raw["on"]
    assert "workflow_dispatch" in raw["on"]
    _assert_gates_use_the_branch_rule(raw)
    steps = raw["jobs"]["terminal-preparation-contracts"]["steps"]
    audit_step = next(
        step
        for step in steps
        if step.get("name") == "Audit reconciled test symbols and platform marker owners"
    )
    assert 'marker_baseline="$V024_PLATFORM_MARKER_BASELINE_SHA"' in audit_step["run"]
    node_step = next(
        step for step in steps if step.get("name") == "Verify the same contract nodes"
    )
    # The v0.24 candidate expands no contract node, so it keeps the exact diff.
    assert "V024" not in node_step["run"]
    assert not _compare_nodes_fixture(V024_MARKER_BASELINE).exists()


def test_v025_profile_inputs_and_gates_mirror_the_v024_branch() -> None:
    manifest = json.loads((CI / "release-inputs.json").read_text(encoding="utf-8"))
    assert manifest["V025_ISOLATION_SOURCE_SHA"] == V025_ISOLATION_SOURCE
    assert manifest["V025_PLATFORM_MARKER_BASELINE_SHA"] == V025_MARKER_BASELINE
    profiles = json.loads((CI / "release-profiles.json").read_text(encoding="utf-8"))
    profile = next(item for item in profiles["profiles"] if item["id"] == "v0.25-integration")
    assert profile == {
        "id": "v0.25-integration",
        "ref": f"refs/heads/{V025_BRANCH}",
        "previousStableSHA": V024_MARKER_BASELINE,
        "targetStableSHA": V025_MARKER_BASELINE,
        "baselineInput": "V025_ISOLATION_SOURCE_SHA",
        "verificationMode": "ancestor",
    }

    raw = yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    _assert_gates_use_the_branch_rule(raw)
    steps = raw["jobs"]["terminal-preparation-contracts"]["steps"]
    audit_step = next(
        step
        for step in steps
        if step.get("name") == "Audit reconciled test symbols and platform marker owners"
    )
    assert 'marker_baseline="$V025_PLATFORM_MARKER_BASELINE_SHA"' in audit_step["run"]
    node_step = next(
        step for step in steps if step.get("name") == "Verify the same contract nodes"
    )
    # The v0.25 candidate expands no contract node, so it keeps the exact diff.
    assert "V025" not in node_step["run"]
    assert not _compare_nodes_fixture(V025_MARKER_BASELINE).exists()


def test_v026_profile_inputs_and_gates_mirror_the_v025_branch() -> None:
    manifest = json.loads((CI / "release-inputs.json").read_text(encoding="utf-8"))
    assert manifest["V026_ISOLATION_SOURCE_SHA"] == V026_ISOLATION_SOURCE
    assert manifest["V026_PLATFORM_MARKER_BASELINE_SHA"] == V026_MARKER_BASELINE
    assert _profile("v0.26-integration") == {
        "id": "v0.26-integration",
        "ref": f"refs/heads/{V026_BRANCH}",
        "previousStableSHA": V025_MARKER_BASELINE,
        "targetStableSHA": V026_MARKER_BASELINE,
        "baselineInput": "V026_ISOLATION_SOURCE_SHA",
        "verificationMode": "ancestor",
    }

    raw = yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    _assert_gates_use_the_branch_rule(raw)
    steps = raw["jobs"]["terminal-preparation-contracts"]["steps"]
    audit_step = next(
        step
        for step in steps
        if step.get("name") == "Audit reconciled test symbols and platform marker owners"
    )
    assert 'marker_baseline="$V026_PLATFORM_MARKER_BASELINE_SHA"' in audit_step["run"]
    node_step = next(
        step for step in steps if step.get("name") == "Verify the same contract nodes"
    )
    # Fork tests left the upstream files; each baseline id has one pinned new id.
    assert node_step["run"].count('--target-sha "$V026_PLATFORM_MARKER_BASELINE_SHA"') == 2
    assert 'echo "CONTRACT_TESTS=$CONTRACT_TESTS" >> "$GITHUB_ENV"' in node_step["run"]


_compare_nodes = _load_script("compare_contract_nodes", "compare-contract-nodes.py")


def _compare_nodes_fixture(target_sha: str) -> Path:
    return _compare_nodes.fixture_path_for(target_sha)


_STALE_ENTRY = "tests/terminals/test_registry.py::test_launch_replaces_stale_running_entry"


def _write_nodes(path: Path, nodes: list[str]) -> Path:
    path.write_text("".join(f"{node}\n" for node in nodes), encoding="utf-8")
    return path


def test_v023_contract_node_fixture_accepts_only_the_upstream_expansion(tmp_path: Path) -> None:
    fixture = json.loads(
        _compare_nodes.fixture_path_for(V023_MARKER_BASELINE).read_text(encoding="utf-8")
    )
    expansions = fixture["expansions"][_STALE_ENTRY]
    upstream = subprocess.check_output(
        ["git", "show", f"{V023_MARKER_BASELINE}:tests/terminals/test_registry.py"],
        cwd=ROOT,
        text=True,
    )
    assert 'ids=["stale-liveness", "stale-error"]' in upstream
    assert 'ids=["gone-target", "replacement"]' in upstream
    before = ["a.py::test_first", _STALE_ENTRY, "a.py::test_last"]
    after = ["a.py::test_first", *expansions, "a.py::test_last"]
    baseline = _write_nodes(tmp_path / "baseline.txt", before)
    candidate = _write_nodes(tmp_path / "candidate.txt", after)
    assert _compare_nodes.compare(baseline, candidate, V023_MARKER_BASELINE) == 6
    with pytest.raises(_compare_nodes.ContractNodeError, match="Contract nodes differ"):
        _compare_nodes.compare(baseline, candidate)


def _top_level_function(source: str, name: str) -> str | None:
    return next(
        (
            ast.get_source_segment(source, node)
            for node in ast.parse(source).body
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name
        ),
        None,
    )


def test_v026_moved_contract_tests_keep_their_baseline_text(tmp_path: Path) -> None:
    fixture = json.loads(_compare_nodes_fixture(V026_MARKER_BASELINE).read_text(encoding="utf-8"))
    whole_tests = {old: new for old, new in fixture["moves"].items() if "[" not in old}
    assert len(whole_tests) == 4
    for old, new in whole_tests.items():
        old_file, name = old.split("::")
        new_file, new_name = new.split("::")
        baseline_source = subprocess.check_output(
            ["git", "show", f"{V026_ISOLATION_SOURCE}:{old_file}"], cwd=ROOT
        ).decode("utf-8")
        moved = _top_level_function((ROOT / new_file).read_text(encoding="utf-8"), new_name)
        assert moved is not None and moved == _top_level_function(baseline_source, name), old

    baseline_nodes = ["tests/a.py::test_unmoved", *fixture["moves"]]
    moved_nodes = _compare_nodes.moved_nodes(baseline_nodes, fixture["moves"])
    baseline = _write_nodes(tmp_path / "baseline.txt", baseline_nodes)
    candidate = _write_nodes(tmp_path / "candidate.txt", moved_nodes[::-1])
    assert _compare_nodes.compare(baseline, candidate, V026_MARKER_BASELINE) == len(moved_nodes)
    candidate = _write_nodes(tmp_path / "candidate.txt", moved_nodes[:-1])
    with pytest.raises(_compare_nodes.ContractNodeError, match="Contract nodes differ"):
        _compare_nodes.compare(baseline, candidate, V026_MARKER_BASELINE)


@pytest.mark.parametrize(
    "candidate_nodes",
    [
        pytest.param(["a.py::test_first", "a.py::test_last"], id="dropped"),
        pytest.param(["a.py::test_first", f"{_STALE_ENTRY}[x]", "a.py::test_last"], id="partial"),
        pytest.param(["a.py::test_first", "a.py::test_renamed", "a.py::test_last"], id="renamed"),
    ],
)
def test_contract_node_comparison_rejects_other_changes(
    tmp_path: Path, candidate_nodes: list[str]
) -> None:
    baseline = _write_nodes(
        tmp_path / "baseline.txt", ["a.py::test_first", _STALE_ENTRY, "a.py::test_last"]
    )
    candidate = _write_nodes(tmp_path / "candidate.txt", candidate_nodes)
    with pytest.raises(_compare_nodes.ContractNodeError):
        _compare_nodes.compare(baseline, candidate, V023_MARKER_BASELINE)


@pytest.mark.parametrize(
    "fixture",
    [
        pytest.param(
            {"targetSha": "0" * 40, "expansions": {"a.py::t": ["a.py::t[1]", "a.py::t[2]"]}},
            id="sha",
        ),
        pytest.param(
            {
                "targetSha": V023_MARKER_BASELINE,
                "expansions": {"a.py::t": ["a.py::u[1]", "a.py::t[2]"]},
            },
            id="other-test",
        ),
        pytest.param(
            {"targetSha": V023_MARKER_BASELINE, "expansions": {"a.py::t": ["a.py::t[1]"]}},
            id="single",
        ),
        pytest.param(
            {
                "targetSha": V023_MARKER_BASELINE,
                "expansions": {"a.py::missing": ["a.py::missing[1]", "a.py::missing[2]"]},
            },
            id="not-baseline",
        ),
        pytest.param(
            {"targetSha": V023_MARKER_BASELINE, "moves": {"tests/b.py::u": "tests/c.py::u"}},
            id="move-not-baseline",
        ),
    ],
)
def test_contract_node_fixture_rejects_unsafe_expansions(tmp_path: Path, fixture: dict) -> None:
    baseline = _write_nodes(tmp_path / "baseline.txt", ["a.py::t"])
    candidate = _write_nodes(tmp_path / "candidate.txt", ["a.py::t[1]", "a.py::t[2]"])
    fixture_path = tmp_path / "fixture.json"
    fixture_path.write_text(json.dumps(fixture), encoding="utf-8")
    with pytest.raises(_compare_nodes.ContractNodeError):
        _compare_nodes.compare(baseline, candidate, V023_MARKER_BASELINE, fixture_path)


def test_workflow_policy_and_release_inputs_match_immutable_e1714() -> None:
    original = subprocess.check_output(
        ["git", "show", f"{E1714_SHA}:.github/workflows/fork-release-ci.yml"], cwd=ROOT, text=True
    )
    candidate = WORKFLOW_PATH.read_text(encoding="utf-8")
    baseline_workflow = _load_workflow(original)
    candidate_workflow = _load_workflow(candidate)
    shared_setup = ["Check out repo", "Set up Python", "Set up uv", "Install dependencies"]
    split_lanes = {
        "windows-seams": ["Windows stable subset"],
        "windows-broader": ["Broader Windows unit sweep", "Upload broader Windows test evidence"],
    }
    # Push triggers were removed on purpose; every other trigger is unchanged.
    expected_on = {key: value for key, value in baseline_workflow["on"].items() if key != "push"}
    # build_only skips the test jobs on manual dispatch and keeps the artifact builds.
    expected_on["workflow_dispatch"] = {
        "inputs": {
            "build_only": {
                "description": (
                    "Build the Windows artifacts without the test jobs (pre-release builds only)"
                ),
                "type": "boolean",
                "default": "false",
            }
        }
    }
    assert candidate_workflow["on"] == expected_on
    for key in ("permissions", "concurrency", "env"):
        assert baseline_workflow[key] == candidate_workflow[key]
    # The serial Windows job was split into three parallel jobs (see split_lanes below).
    expected_jobs = list(baseline_workflow["jobs"])
    native_index = expected_jobs.index("windows-native")
    expected_jobs[native_index + 1 : native_index + 1] = list(split_lanes)
    assert list(candidate_workflow["jobs"]) == expected_jobs

    extracted_steps = {
        "Stage candidate release inputs",
        "Fork release tooling contracts",
        "Release input staging contracts",
        "Verify approved relay capability and reader safety",
        "Verify real Windows status fallback after psmux installation",
        "Upload real Windows status fallback evidence",
        "Verify maintenance tooling and boundary contracts",
        "Verify Windows bundle ownership contracts",
        "Audit executed Windows startup contract identities",
        "Verify local-tool and content-search transports",
        "Record inspected Windows bundle provenance",
        "Verify inspected Windows bundle provenance before upload",
        "Verify inspected Windows desktop provenance before upload",
        "Upstream-compatibility seam regressions",
        "Claude native main, bridge and forwarder suites",
        "Broader Windows sweep summary",
        "Activate the pinned pnpm through corepack",
        "Desktop fork shutdown and auth regressions",
    }
    changed_commands = {
        "Focused Windows release regressions",
        "Broader Windows unit sweep",
        "Audit reconciled test symbols and platform marker owners",
        "Build optional native launcher candidate",
        "Assert bundled web UI, native asset and console entry points",
        "Assemble Windows bundle",
        "Select the source-matched baseline implementation",
        "Test upstream-style artifact installer and uninstaller",
        "Verify the same contract nodes",
        "Focused integration tests",
        "Ruff Windows integration surfaces",
        "Install psmux",
        "Windows hook and shell consumer tests",
        # The Windows bridge cases moved to test_claude_native_bridge_windows.py.
        "Verify candidate buffer routing and paste failure safety",
        "Claude chat paste routing and failure safety",
        # Adds --extra copilot: the Copilot mode tests need the SDK types.
        "Install focused test and lint dependencies",
    }
    expected_additions = {
        "terminal-preparation-contracts": [
            "Stage candidate release inputs",
            "Fork release tooling contracts",
            "Verify maintenance tooling and boundary contracts",
            "Verify Windows bundle ownership contracts",
            "Verify approved relay capability and reader safety",
        ],
        "focused-linux": [
            "Verify local-tool and content-search transports",
            "Release input staging contracts",
            "Desktop fork shutdown and auth regressions",
        ],
        "windows-native": [
            "Verify local-tool and content-search transports",
            "Activate the pinned pnpm through corepack",
            "Release input staging contracts",
            "Desktop fork shutdown and auth regressions",
            "Verify real Windows status fallback after psmux installation",
            "Audit executed Windows startup contract identities",
            "Upload real Windows status fallback evidence",
            "Claude native main, bridge and forwarder suites",
        ],
        "windows-seams": ["Upstream-compatibility seam regressions"],
        "windows-broader": ["Broader Windows sweep summary"],
        "build-windows-artifact": [
            "Stage candidate release inputs",
            "Activate the pinned pnpm through corepack",
            "Record inspected Windows bundle provenance",
            "Verify inspected Windows bundle provenance before upload",
        ],
        "build-windows-desktop-artifact": [
            "Activate the pinned pnpm through corepack",
            "Verify inspected Windows desktop provenance before upload",
        ],
    }
    # The Windows work runs in three parallel jobs, each with its own budget.
    # windows-seams: two test batches of about 25 min each outgrew 50 min (2026-12-21).
    # focused-linux: 27 min of tests before the last wave of 0.26, more than 30 after it.
    changed_timeouts = {"focused-linux": "45", "windows-native": "30", "windows-seams": "75"}
    split_needs = ["focused-linux", "windows-native", "windows-seams", "windows-broader"]
    split_results = (
        "needs.windows-native.result == 'success' && "
        "needs.windows-seams.result == 'success' && "
        "needs.windows-broader.result == 'success' &&"
    )
    # pnpm 11's standalone setup loses its PATH shim on Windows runners, so the Windows jobs
    # set up Node here and activate the pinned pnpm through corepack in the next step.
    windows_pnpm_steps = {
        ("windows-native", "Set up pnpm for desktop shutdown regressions"),
        ("build-windows-artifact", "Set up pnpm"),
        ("build-windows-desktop-artifact", "Set up pnpm"),
    }
    windows_pnpm_setup = {
        "uses": "actions/setup-node@49933ea5288caeca8642d1e84afbd3f7d6820020",
        "with": {"node-version": "22"},
    }
    moved_inputs = {
        "CHARACTERIZATION_SHA",
        "VALIDATED_BASE_SHA",
        "RELEASE_SOURCE_SHA",
        "ISOLATION_SOURCE_SHA",
        "CONTRACT_TESTS",
    }
    for job_name, baseline_job in baseline_workflow["jobs"].items():
        candidate_job = candidate_workflow["jobs"][job_name]
        policy_keys = (
            "name",
            "if",
            "needs",
            "runs-on",
            "timeout-minutes",
            "strategy",
            "permissions",
        )
        for key in policy_keys:
            expected_value = baseline_job.get(key)
            if key == "timeout-minutes" and job_name in changed_timeouts:
                expected_value = changed_timeouts[job_name]
            if key == "if" and expected_value:
                # The dead push disjunct went away with the push trigger.
                expected_value = expected_value.replace(
                    "(github.event_name == 'push' || github.event_name == 'workflow_dispatch')",
                    "github.event_name == 'workflow_dispatch'",
                )
            if job_name.startswith("build-windows") and key == "needs":
                expected_value = split_needs
            if job_name.startswith("build-windows") and key == "if":
                expected_value = (
                    "${{ !cancelled() && github.event_name == 'workflow_dispatch' && "
                    "(inputs.build_only || (needs.focused-linux.result == 'success' && "
                    + split_results.removesuffix(" &&")
                    + ")) }}"
                )
            elif key == "if" and expected_value:
                expected_value = expected_value.replace("${{ ", "${{ !inputs.build_only && ", 1)
            assert expected_value == candidate_job.get(key), (job_name, key)
        baseline_env = dict(baseline_job.get("env", {}))
        candidate_env = dict(candidate_job.get("env", {}))
        if job_name == "windows-native":
            candidate_env.pop("PSMUX_VERSION")
        if job_name == "terminal-preparation-contracts":
            assert candidate_env.pop("RELEASE_REF") == (
                "refs/heads/${{ github.base_ref || github.ref_name }}"
            )
            baseline_env = {
                key: value for key, value in baseline_env.items() if key not in moved_inputs
            }
        assert baseline_env == candidate_env, (job_name, "env")

        old_steps = baseline_job["steps"]
        moved_names = {name for names in split_lanes.values() for name in names}
        if job_name == "windows-native":
            old_steps = [step for step in old_steps if step["name"] not in moved_names]
        new_steps = candidate_job["steps"]
        old_names = [step.get("name", step.get("uses")) for step in old_steps]
        new_names = [step.get("name", step.get("uses")) for step in new_steps]
        assert [name for name in new_names if name in extracted_steps] == (
            expected_additions[job_name]
        )
        assert [name for name in new_names if name not in extracted_steps] == old_names, job_name
        new_by_name = {step.get("name", step.get("uses")): step for step in new_steps}
        for old_step in old_steps:
            name = old_step.get("name", old_step.get("uses"))
            new_step = new_by_name[name]
            for key in ("uses", "if", "with", "shell", "env", "working-directory", "id"):
                expected = old_step.get(key)
                if (job_name, name) in windows_pnpm_steps and key in ("uses", "with"):
                    expected = windows_pnpm_setup[key]
                if name == "Upload baseline and candidate contract evidence" and key == "with":
                    expected = dict(expected)
                    expected["path"] = expected["path"].replace(
                        "isolation-candidate.xml\n",
                        "isolation-candidate.xml\nisolation-relay-capability.xml\n",
                    )
                assert expected == new_step.get(key), (job_name, name, key)
            if name not in changed_commands:
                expected_run = old_step.get("run")
                assert expected_run == new_step.get("run"), (job_name, name, "run")

    native_baseline = baseline_workflow["jobs"]["windows-native"]
    baseline_by_name = {step["name"]: step for step in native_baseline["steps"]}
    # Each lane installs the tools the old serial job had installed before its steps ran.
    lane_order = {
        "windows-seams": [
            "Install ripgrep",
            "Windows stable subset",
            "Install psmux",
            "Upstream-compatibility seam regressions",
        ],
        "windows-broader": [
            "Install ripgrep",
            "Install psmux",
            "Broader Windows unit sweep",
            "Broader Windows sweep summary",
            "Upload broader Windows test evidence",
        ],
    }
    for lane_name, moved in split_lanes.items():
        lane_job = candidate_workflow["jobs"][lane_name]
        for key in ("needs", "if", "runs-on"):
            expected_value = native_baseline[key]
            if key == "if":
                expected_value = expected_value.replace("${{ ", "${{ !inputs.build_only && ", 1)
            assert lane_job[key] == expected_value, (lane_name, key)
        native_env = candidate_workflow["jobs"]["windows-native"]["env"]
        expected_env = {
            "OMNIGENT_SKIP_WEB_UI": "true",
            "PSMUX_VERSION": native_env["PSMUX_VERSION"],
        }
        assert lane_job["env"] == expected_env, lane_name
        lane_steps = {step["name"]: step for step in lane_job["steps"]}
        assert list(lane_steps)[: len(shared_setup)] == shared_setup, lane_name
        for name in shared_setup:
            for key in ("uses", "with", "run"):
                assert lane_steps[name].get(key) == baseline_by_name[name].get(key), (name, key)
        assert list(lane_steps)[len(shared_setup) :] == lane_order[lane_name], lane_name
        # "Install psmux" is copied: it also stays in windows-native.
        copied = ["Install psmux"]
        native_candidate = {
            s["name"]: s for s in candidate_workflow["jobs"]["windows-native"]["steps"]
        }
        # ripgrep is installed the same way as in windows-native's transport step.
        transport_run = native_candidate["Verify local-tool and content-search transports"]["run"]
        assert lane_steps["Install ripgrep"]["run"] in transport_run, lane_name
        for name in copied:
            assert lane_steps[name] == native_candidate[name], name
        for name in moved:
            for key in ("uses", "if", "with", "shell", "env", "run"):
                if key == "run" and name in changed_commands:
                    continue
                assert lane_steps[name].get(key) == baseline_by_name[name].get(key), (name, key)

    release_fixture = json.loads(RELEASE_INPUT_FIXTURE.read_text(encoding="utf-8"))
    manifest = json.loads((CI / "release-inputs.json").read_text(encoding="utf-8"))
    original_inputs = baseline_workflow["jobs"]["terminal-preparation-contracts"]["env"]
    release_sha_fields = (
        "CHARACTERIZATION_SHA",
        "VALIDATED_BASE_SHA",
        "RELEASE_SOURCE_SHA",
        "ISOLATION_SOURCE_SHA",
    )
    for key in release_sha_fields:
        assert manifest[key] == original_inputs[key] == release_fixture["inputs"][key]
    assert manifest["CONTRACT_TESTS"] == original_inputs["CONTRACT_TESTS"].split()
    assert manifest["CONTRACT_TESTS"] == release_fixture["inputs"]["CONTRACT_TESTS"]
    launcher_command = baseline_workflow["jobs"]["build-windows-artifact"]["steps"]
    launcher_step = next(
        step
        for step in launcher_command
        if step.get("name") == "Build optional native launcher candidate"
    )
    pins = re.search(r"--toolset-version ([0-9.]+).*--sdk-version ([0-9.]+)", launcher_step["run"])
    assert pins is not None
    assert manifest["WINDOWS_LAUNCHER_TOOLSET_VERSION"] == pins.group(1)
    assert pins.group(1) == release_fixture["inputs"]["WINDOWS_LAUNCHER_TOOLSET_VERSION"]
    assert manifest["WINDOWS_SDK_VERSION"] == pins.group(2)
    assert pins.group(2) == release_fixture["inputs"]["WINDOWS_SDK_VERSION"]
    terminal_steps = baseline_workflow["jobs"]["terminal-preparation-contracts"]["steps"]
    checkout_index = next(
        i
        for i, step in enumerate(terminal_steps)
        if step.get("name") == "Check out isolation candidate"
    )
    selection_index = next(
        i
        for i, step in enumerate(terminal_steps)
        if step.get("name") == "Select the source-matched baseline implementation"
    )
    candidate_steps = candidate_workflow["jobs"]["terminal-preparation-contracts"]["steps"]
    stage_index = next(
        i
        for i, step in enumerate(candidate_steps)
        if step.get("name") == "Stage candidate release inputs"
    )
    candidate_selection_index = next(
        i
        for i, step in enumerate(candidate_steps)
        if step.get("name") == "Select the source-matched baseline implementation"
    )
    assert checkout_index < selection_index
    assert stage_index < candidate_selection_index
    assert '--stage "$RUNNER_TEMP/omnigent-release-inputs"' in candidate_steps[stage_index]["run"]
    assert candidate_steps[stage_index]["run"] == (
        "set -euo pipefail\n"
        "node .github/scripts/ci/read-release-inputs.mjs --stage "
        '"$RUNNER_TEMP/omnigent-release-inputs" --github-env "$GITHUB_ENV" '
        '--ref "$GITHUB_REF" --candidate-sha "$GITHUB_SHA"\n'
    )
    assert candidate_steps[candidate_selection_index]["run"] == (
        "set -euo pipefail\n"
        'test "$RELEASE_CANDIDATE_SHA" = "$GITHUB_SHA"\n'
        'test "$(git rev-parse HEAD)" = "$RELEASE_CANDIDATE_SHA"\n'
        'baseline="$RELEASE_BASELINE_SHA"\n'
        'case "$RELEASE_BASELINE_CHECK" in\n'
        "  ancestor)\n"
        '    git merge-base --is-ancestor "$baseline" "$RELEASE_CANDIDATE_SHA"\n'
        "    ;;\n"
        "  characterization-parent)\n"
        '    test "$(git rev-parse "$baseline^")" = "$RELEASE_CHARACTERIZATION_PARENT_SHA"\n'
        '    git diff --exit-code "$RELEASE_CHARACTERIZATION_PARENT_SHA" "$baseline" '
        "-- omnigent pyproject.toml uv.lock\n"
        "    ;;\n"
        '  *) echo "Unsupported release baseline check" >&2; exit 1 ;;\n'
        "esac\n"
        'git switch --detach "$baseline"\n'
        'test "$(git rev-parse HEAD)" = "$baseline"\n'
        'echo "Baseline source: $baseline"\n'
    )
    candidate_launcher_step = next(
        step
        for step in candidate_workflow["jobs"]["build-windows-artifact"]["steps"]
        if step.get("name") == "Build optional native launcher candidate"
    )
    assert "WINDOWS_LAUNCHER_TOOLSET_VERSION" in candidate_launcher_step["run"]


def test_maintenance_gates_are_branch_scoped_and_cover_real_cli_entrypoints() -> None:
    workflow = _load_workflow()
    condition = "${{ github.ref == 'refs/heads/windows-parity/v0.20-isolation-p3-p5' }}"
    steps = workflow["jobs"]["terminal-preparation-contracts"]["steps"]
    gate = next(
        step
        for step in steps
        if step.get("name") == "Verify maintenance tooling and boundary contracts"
    )
    assert gate["if"] == condition
    assert gate["shell"] == "bash" and "continue-on-error" not in gate
    for test_path in (
        "tests/scripts/test_windows_delta_inventory.py",
        "tests/scripts/test_windows_contracts.py",
        "tests/scripts/test_web_checkout_eol.py",
        "tests/scripts/test_windows_bundle_provenance.py",
        "tests/e2e/test_windows_bundle_provenance_e2e.py",
        "tests/scripts/test_windows_desktop_provenance.py",
        "tests/e2e/test_windows_desktop_provenance_e2e.py",
        "tests/runner/test_routing.py",
        "tests/runner/transports/ws_tunnel/test_transport.py",
        "tests/e2e/test_windows_delta_inventory_e2e.py",
        "tests/e2e/test_windows_contracts_e2e.py",
        ".github/scripts/ci/release-profiles.test.mjs",
    ):
        assert test_path in gate["run"]
    assert '--repository "$GITHUB_WORKSPACE"' in gate["run"]
    native_steps = workflow["jobs"]["windows-native"]["steps"]
    names = [step["name"] for step in native_steps]
    identity_name = "Audit executed Windows startup contract identities"
    assert names.index(
        "Verify real Windows status fallback after psmux installation"
    ) < names.index(identity_name)
    identity_gate = native_steps[names.index(identity_name)]
    assert identity_gate["if"] == condition
    assert "continue-on-error" not in identity_gate
    assert "git rev-parse HEAD" in identity_gate["run"]
    assert "--source-sha $env:GITHUB_SHA" in identity_gate["run"]
    assert "--junit windows-status-fallback.xml" in identity_gate["run"]


def test_reconciliation_gate_is_separate_from_frozen_contract_selection() -> None:
    workflow = _load_workflow()
    steps = workflow["jobs"]["terminal-preparation-contracts"]["steps"]
    gate = next(
        step
        for step in steps
        if step.get("name") == "Verify approved relay capability and reader safety"
    )
    assert gate["if"] == "${{ github.ref == 'refs/heads/windows-parity/v0.20-isolation-p3-p5' }}"
    assert "test_windows_claude_role_launch_uses_supported_status_fallback" in gate["run"]
    assert (
        "tests/terminals/test_program_status_windows.py::"
        "test_windows_reader_uses_non_signalling_probe"
    ) in gate["run"]
    assert "--reruns 0" in gate["run"]
    assert "isolation-relay-capability.xml" in gate["run"]


def test_bundle_ownership_gate_and_artifact_roundtrip_keep_safety_checks() -> None:
    workflow = _load_workflow()
    gate = next(
        step
        for step in workflow["jobs"]["terminal-preparation-contracts"]["steps"]
        if step.get("name") == "Verify Windows bundle ownership contracts"
    )
    assert gate["if"] == (
        "${{ matrix.os == 'windows-2025' && "
        "github.ref == 'refs/heads/windows-parity/v0.20-isolation-p3-p5' }}"
    )
    assert "continue-on-error" not in gate
    for path in (
        "tests/scripts/test_install_windows_bundle_ps1.py",
        "tests/scripts/test_windows_bundle_state_ps1.py",
        "tests/scripts/test_windows_bundle_installer_caller.py",
        "tests/scripts/test_uninstall_windows_bundle_ps1.py",
    ):
        assert path in gate["run"]
    roundtrip = next(
        step
        for step in workflow["jobs"]["build-windows-artifact"]["steps"]
        if step.get("name") == "Test upstream-style artifact installer and uninstaller"
    )
    command = roundtrip["run"]
    assert roundtrip["shell"] == "pwsh" and "continue-on-error" not in roundtrip
    assert command.count("-NoPath -SkipPsmux") == 2
    assert command.count("Assert-UvEnvironmentRestored") == 6
    for literal in (
        '"UV_SYSTEM_CERTS", "UV_TOOL_DIR", "UV_TOOL_BIN_DIR"',
        '[guid]::NewGuid().ToString("N")',
        '".omnigent-bundle-receipt.json"',
        '$receipt.product -ne "omnigent-windows-bundle"',
        '"unrelated-sentinel.txt"',
        "-not [IO.File]::Exists($omni)",
        "-not [IO.File]::Exists($receiptPath)",
        "[IO.File]::Delete($sentinel)",
        "if (Test-Path $installDir)",
    ):
        assert literal in command
    for smoke in (
        "& $omni --version",
        "& $omni --help",
        "& $omni server --help",
        "& $omni host --help",
        "& $omnigent --version",
    ):
        assert smoke in command
    assert "Remove-Item" not in command


def test_transport_gates_preserve_platform_selection_and_real_windows_execution() -> None:
    workflow = _load_workflow()
    for job_name in ("focused-linux", "windows-native"):
        gate = next(
            step
            for step in workflow["jobs"][job_name]["steps"]
            if step.get("name") == "Verify local-tool and content-search transports"
        )
        assert gate["if"] == (
            "${{ github.ref == 'refs/heads/windows-parity/v0.20-isolation-p3-p5' }}"
        )
        assert "continue-on-error" not in gate
        assert "tests/tools/test_local.py" in gate["run"]
        assert "tests/runner/test_content_search_windows.py" in gate["run"]
        assert "--reruns 0" in gate["run"] and "--timeout=30" in gate["run"]
        assert "--junitxml=local-tool-search-transports.xml" in gate["run"]
        if job_name == "windows-native":
            assert gate["shell"] == "pwsh"
            assert gate["env"] == {"PYTHONUTF8": "0"}
            assert "assert sys.flags.utf8_mode == 0" in gate["run"]
            for identity in (
                "test_windows_content_search_uses_supplied_workspace",
                "test_invoke_unicode_with_debug_stdout[plain]",
                "test_invoke_unicode_with_debug_stdout[uv]",
            ):
                assert identity in gate["run"]
            assert "$cases.Count -ne 1" in gate["run"]
            assert 'SelectNodes("skipped | failure | error").Count -ne 0' in gate["run"]
            assert "Get-Command rg" in gate["run"]


def test_bundle_body_fixture_matches_immutable_e1714_workflow() -> None:
    fixture = json.loads(WINDOWS_FIXTURE.read_text(encoding="utf-8"))
    original = subprocess.check_output(
        ["git", "show", f"{E1714_SHA}:.github/workflows/fork-release-ci.yml"],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
    )
    workflow = yaml.load(original, Loader=yaml.BaseLoader)
    steps = workflow["jobs"]["build-windows-artifact"]["steps"]
    assemble_step = next(step for step in steps if step.get("name") == "Assemble Windows bundle")
    pattern = re.compile(
        r"@'\n(.*?)\n'@ \| Set-Content -Encoding (ascii|utf8) "
        r"windows-bundle\\(INSTALL\.cmd|UNINSTALL\.cmd|README\.txt)",
        re.DOTALL,
    )
    bodies = {name: body + "\n" for body, _encoding, name in pattern.findall(assemble_step["run"])}
    assert bodies["INSTALL.cmd"] == fixture["installCommand"]
    assert bodies["UNINSTALL.cmd"] == fixture["uninstallCommand"]
    readme = fixture["readmeTemplate"].replace(
        "   .\\install.ps1 -NoSystemCertificates",
        fixture["readmeNoSystemCertificatesLine"],
    )
    assert bodies["README.txt"] == readme


def test_audit_rejects_missing_test_symbol() -> None:
    path = "tests/example.py"
    baseline = "import pytest\ndef test_kept():\n    pass\ndef test_removed():\n    pass\n"
    candidate = "import pytest\ndef test_kept():\n    pass\n"
    with pytest.raises(_audit.PlatformMarkerAuditError, match="missing test symbols"):
        _audit.audit_source_pair(path, baseline, candidate, {"gatewayFailure": {}})


def test_audit_rejects_lost_decorator() -> None:
    path = "tests/example.py"
    baseline = "import pytest\n@pytest.mark.timeout(20)\ndef test_kept():\n    pass\n"
    candidate = "import pytest\ndef test_kept():\n    pass\n"
    with pytest.raises(_audit.PlatformMarkerAuditError, match="lost decorator"):
        _audit.audit_source_pair(path, baseline, candidate, {"gatewayFailure": {}})


def test_audit_rejects_an_unexpected_decorator() -> None:
    path = "tests/example.py"
    baseline = "import pytest\ndef test_kept():\n    pass\n"
    candidate = "import pytest\n@pytest.mark.skip\ndef test_kept():\n    pass\n"
    with pytest.raises(
        _audit.PlatformMarkerAuditError,
        match="unexpected or misplaced decorators",
    ):
        _audit.audit_source_pair(path, baseline, candidate, {"gatewayFailure": {}})


def test_audit_rejects_a_platform_marker_moved_to_the_wrong_owner() -> None:
    path = "tests/slow_ready.py"
    first = "test_first_message_survives_slow_terminal_startup"
    second = "test_slash_command_waits_for_a_silently_booting_terminal"
    baseline = f"import pytest\ndef {first}():\n    pass\ndef {second}():\n    pass\n"
    candidate = (
        "import pytest\n"
        f"def {first}():\n    pass\n"
        f"@pytest.mark.posix_only\ndef {second}():\n    pass\n"
    )
    fixture = {"expectedPosix": {path: [first]}, "gatewayFailure": {}}
    with pytest.raises(
        _audit.PlatformMarkerAuditError,
        match="unexpected or misplaced decorators",
    ):
        _audit.audit_source_pair(path, baseline, candidate, fixture)


def test_audit_rejects_a_changed_tmux_psmux_matrix() -> None:
    path = "tests/bridge.py"
    name = "test_inject_user_message_pastes_content_then_submits"
    baseline = f"import pytest\ndef {name}():\n    pass\n"
    candidate = (
        "import pytest\n"
        '@pytest.mark.parametrize("windows", [True, False], ids=["psmux", "tmux"])\n'
        f"def {name}():\n    pass\n"
    )
    fixture = {"expectedWindowsMatrix": {path: [name]}, "gatewayFailure": {}}
    with pytest.raises(
        _audit.PlatformMarkerAuditError,
        match="unexpected or misplaced decorators",
    ):
        _audit.audit_source_pair(path, baseline, candidate, fixture)


def test_audit_keeps_gateway_failure_cases_exact_and_portable() -> None:
    fixture = _fixture_contract()
    gateway = fixture["gatewayFailure"]
    baseline = f"import pytest\n@{gateway['target']}\ndef {gateway['test']}():\n    pass\n"
    candidate = f"import pytest\n@{gateway['portable']}\ndef {gateway['test']}():\n    pass\n"
    assert _audit.audit_source_pair(gateway["path"], baseline, candidate, fixture) == 1
    changed = candidate.replace("time.sleep(30)", "time.sleep(31)")
    with pytest.raises(_audit.PlatformMarkerAuditError, match="portable gateway cases changed"):
        _audit.audit_source_pair(gateway["path"], baseline, changed, fixture)


def _write_wheel(path: Path, *, include_ui: bool = True, valid_digest: bool = True) -> bytes:
    asset = b"pinned launcher resource bytes"
    digest = hashlib.sha256(asset if valid_digest else b"other bytes").hexdigest()
    manifest = json.dumps(
        {
            "filename": "private_job_launcher-x64.exe",
            "sha256": digest,
            "build": {"reproducible_verified": True},
        }
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("omnigent/resources/windows_launcher/manifest.json", manifest)
        archive.writestr("omnigent/resources/windows_launcher/private_job_launcher-x64.exe", asset)
        if include_ui:
            archive.writestr("omnigent/server/static/web-ui/index.html", "<main />")
            archive.writestr("omnigent/server/static/web-ui/app.js", "boot()")
        archive.writestr(
            "omnigent-0.20.0.dist-info/entry_points.txt",
            "[console_scripts]\nomni = omnigent.cli:main\nomnigent = omnigent.cli:main\n",
        )
    return asset


def test_wheel_verifier_preserves_resource_ui_and_console_entrypoint_checks(
    tmp_path: Path,
) -> None:
    fixture = json.loads(WINDOWS_FIXTURE.read_text(encoding="utf-8"))
    wheel = tmp_path / "omnigent-0.20.0-py3-none-any.whl"
    _write_wheel(wheel)

    assert _wheel_verifier.verify_wheel(
        tmp_path,
        expected_version=fixture["expectedVersion"],
        source_sha=fixture["sourceSha"],
    ) == str(wheel)


@pytest.mark.parametrize(
    ("include_ui", "valid_digest", "failure"),
    [
        (False, True, "web UI bundle missing"),
        (True, False, "native asset digest mismatch"),
    ],
)
def test_wheel_verifier_rejects_existing_resource_and_ui_failures(
    tmp_path: Path, include_ui: bool, valid_digest: bool, failure: str
) -> None:
    _write_wheel(
        tmp_path / "omnigent-0.20.0-py3-none-any.whl",
        include_ui=include_ui,
        valid_digest=valid_digest,
    )
    with pytest.raises(_wheel_verifier.WheelVerificationError, match=failure):
        _wheel_verifier.verify_wheel(
            tmp_path,
            expected_version="0.20.0",
            source_sha="e1714c416d2608f7bfd5bf4ea93ee81b108d7311",
        )


def test_wheel_verifier_does_not_add_a_single_wheel_cardinality_rule(tmp_path: Path) -> None:
    first = tmp_path / "omnigent-0.19.0-py3-none-any.whl"
    last = tmp_path / "omnigent-0.20.0-py3-none-any.whl"
    _write_wheel(first)
    _write_wheel(last)

    assert _wheel_verifier.verify_wheel(
        tmp_path,
        expected_version="0.20.0",
        source_sha="e1714c416d2608f7bfd5bf4ea93ee81b108d7311",
    ) == str(last)


def test_bundle_assembly_preserves_template_bytes_layout_and_wheel_checksums(
    tmp_path: Path,
) -> None:
    fixture = json.loads(WINDOWS_FIXTURE.read_text(encoding="utf-8"))
    repository = tmp_path / "repository"
    for source_name in _bundle_assembler.BUNDLE_FILES:
        source = repository / source_name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(f"fixture:{source_name}\n", encoding="utf-8")
    wheels = tmp_path / "dist"
    wheels.mkdir()
    wheel_bytes = {
        "omnigent-0.20.0-py3-none-any.whl": b"core wheel fixture",
        "omnigent_client-0.20.0-py3-none-any.whl": b"client wheel fixture",
        "omnigent_ui_sdk-0.20.0-py3-none-any.whl": b"ui sdk wheel fixture",
        "other-0.20.0-py3-none-any.whl": b"additional wheel remains allowed",
    }
    for filename, contents in wheel_bytes.items():
        (wheels / filename).write_bytes(contents)
    output = tmp_path / "windows-bundle"

    _bundle_assembler.assemble_bundle(
        repository,
        wheels,
        output,
        expected_version=fixture["expectedVersion"],
        source_sha=fixture["sourceSha"],
    )

    expected_names = {
        "INSTALL.cmd",
        "UNINSTALL.cmd",
        "README.txt",
        "install.ps1",
        "uninstall.ps1",
        "windows_bundle_state.ps1",
        "windows_safe_pytest.ps1",
        "SHA256SUMS.txt",
        "wheels",
    }
    assert {path.name for path in output.iterdir()} == expected_names
    assert (output / "windows_bundle_state.ps1").read_bytes() == (
        repository / "scripts/windows_bundle_state.ps1"
    ).read_bytes()
    newline = "\r\n" if fixture["lineEnding"] == "CRLF" else "\n"
    expected_install = fixture["installCommand"].replace("\n", newline).encode("ascii")
    expected_uninstall = fixture["uninstallCommand"].replace("\n", newline).encode("ascii")
    assert (output / "INSTALL.cmd").read_bytes() == expected_install
    assert (output / "UNINSTALL.cmd").read_bytes() == expected_uninstall
    readme = fixture["readmeTemplate"].replace(
        "   .\\install.ps1 -NoSystemCertificates",
        fixture["readmeNoSystemCertificatesLine"],
    )
    assert (output / "README.txt").read_bytes() == readme.replace("\n", newline).encode("utf-8")
    assert {path.name for path in (output / "wheels").iterdir()} == set(wheel_bytes)
    expected_sums = (
        "\r\n".join(
            f"{hashlib.sha256(contents).hexdigest()}  {filename}"
            for filename, contents in sorted(wheel_bytes.items())
        )
        + "\r\n"
    )
    assert (output / "SHA256SUMS.txt").read_bytes() == expected_sums.encode("ascii")


def test_bundle_assembly_ships_checksummed_constraints_after_the_wheels(tmp_path: Path) -> None:
    repository = tmp_path / "repository"
    for source_name in _bundle_assembler.BUNDLE_FILES:
        source = repository / source_name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("source\n", encoding="utf-8")
    wheels = tmp_path / "dist"
    wheels.mkdir()
    (wheels / "first.whl").write_bytes(b"first")
    constraints = tmp_path / "constraints-source.txt"
    # The lock export lists the repository's own path packages; uv refuses them as constraints.
    constraints.write_text(
        "requests==2.0.0\n"
        "file:///D:/a/omnigent/omnigent/sdks/python-client\n"
        "-e ./sdks/ui-sdk\n"
        "omnigent-client @ file:///D:/a/omnigent/omnigent/sdks/python-client\n",
        encoding="utf-8",
    )
    output = tmp_path / "bundle"
    sha = "e1714c416d2608f7bfd5bf4ea93ee81b108d7311"

    _bundle_assembler.assemble_bundle(
        repository,
        wheels,
        output,
        expected_version="0.20.0",
        source_sha=sha,
        constraints_file=constraints,
    )
    shipped = (output / "constraints.txt").read_bytes()
    assert shipped == b"requests==2.0.0\r\n"
    lines = (output / "SHA256SUMS.txt").read_bytes().decode("ascii").splitlines()
    assert lines[-1] == f"{hashlib.sha256(shipped).hexdigest()}  constraints.txt"
    assert len(lines) == 2

    empty = tmp_path / "empty-constraints.txt"
    empty.write_text("\n", encoding="utf-8")
    with pytest.raises(_bundle_assembler.BundleAssemblyError, match="Constraints file is empty"):
        _bundle_assembler.assemble_bundle(
            repository,
            wheels,
            tmp_path / "other",
            expected_version="0.20.0",
            source_sha=sha,
            constraints_file=empty,
        )


def test_bundle_installer_pins_uv_psmux_and_dependency_constraints() -> None:
    installer = (ROOT / "scripts" / "install_windows_bundle.ps1").read_text(encoding="utf-8")
    assert '$script:UvVersion = "0.13.4"' in installer
    assert '$script:PsmuxVersion = "3.4.0"' in installer
    assert "Astral-sh.Uv -e --version $script:UvVersion" in installer
    assert "marlocarlo.psmux -e --version $script:PsmuxVersion" in installer
    assert "--constraints $constraintsFile" in installer
    assert installer.index("Assert-OmnigentBundleChecksums") < installer.index(
        "& $uv tool install"
    )


def test_docker_publish_image_tag_is_required_without_a_default() -> None:
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/fork-docker-build.yml").read_text("utf-8")
    )
    image_tag = workflow[True]["workflow_dispatch"]["inputs"]["image_tag"]
    assert image_tag["required"] is True
    assert "default" not in image_tag


def test_provenance_gates_record_then_verify_before_upload_without_changing_policy() -> None:
    workflow = _load_workflow()
    steps = workflow["jobs"]["build-windows-artifact"]["steps"]
    names = [step["name"] for step in steps]
    record = "Record inspected Windows bundle provenance"
    verify = "Verify inspected Windows bundle provenance before upload"
    assert names.index("Assemble Windows bundle") < names.index(record)
    assert names.index(record) < names.index(
        "Test upstream-style artifact installer and uninstaller"
    )
    assert names.index("Test upstream-style artifact installer and uninstaller") < names.index(
        verify
    )
    assert names.index(verify) < names.index("Upload Windows artifact")
    for name in (record, verify):
        step = steps[names.index(name)]
        assert (
            step["if"] == "${{ github.ref == 'refs/heads/windows-parity/v0.20-isolation-p3-p5' }}"
        )
        assert step["shell"] == "pwsh"
        assert "continue-on-error" not in step
        assert "--source-sha $env:GITHUB_SHA" in step["run"]
        assert "--expected-version $expectedVersion" in step["run"]
        assert "--repository-root ." in step["run"]
        assert "(git rev-parse HEAD) -ne $env:GITHUB_SHA" in step["run"]
    assert "--write-manifest" in steps[names.index(record)]["run"]
    assert "--write-manifest" not in steps[names.index(verify)]["run"]


def test_desktop_provenance_gate_inspects_archive_without_changing_build_policy() -> None:
    workflow = _load_workflow()
    steps = workflow["jobs"]["build-windows-desktop-artifact"]["steps"]
    names = [step["name"] for step in steps]
    name = "Verify inspected Windows desktop provenance before upload"
    assert names.index("Build Windows desktop ZIP without publishing") < names.index(name)
    assert names.index(name) < names.index("Upload Windows desktop artifact")
    step = steps[names.index(name)]
    assert step["if"] == "${{ github.ref == 'refs/heads/windows-parity/v0.20-isolation-p3-p5' }}"
    assert step["shell"] == "pwsh" and "continue-on-error" not in step
    assert "(git rev-parse HEAD) -ne $env:GITHUB_SHA" in step["run"]
    assert "--archive $desktopArchives[0].FullName" in step["run"]
    assert "--source-sha $env:GITHUB_SHA" in step["run"]
    assert "--expected-version $desktopVersion" in step["run"]


def test_bundle_assembly_requires_wheels_but_not_a_specific_wheel_count(tmp_path: Path) -> None:
    repository = tmp_path / "repository"
    for source_name in _bundle_assembler.BUNDLE_FILES:
        source = repository / source_name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("source\n", encoding="utf-8")
    wheels = tmp_path / "dist"
    wheels.mkdir()
    (wheels / "first.whl").write_bytes(b"first")
    (wheels / "second.whl").write_bytes(b"second")
    output = tmp_path / "bundle"

    _bundle_assembler.assemble_bundle(
        repository,
        wheels,
        output,
        expected_version="0.20.0",
        source_sha="e1714c416d2608f7bfd5bf4ea93ee81b108d7311",
    )
    assert len(list((output / "wheels").glob("*.whl"))) == 2
    with pytest.raises(_bundle_assembler.BundleAssemblyError, match="No wheel artifacts"):
        _bundle_assembler.assemble_bundle(
            repository,
            tmp_path / "empty-dist",
            tmp_path / "empty-bundle",
            expected_version="0.20.0",
            source_sha="e1714c416d2608f7bfd5bf4ea93ee81b108d7311",
        )


def test_a_posix_marker_may_live_in_the_fork_plugin_but_not_nowhere() -> None:
    path = "tests/example_test.py"
    source = "def test_needs_posix():\n    pass\n"
    fixture = {"expectedPosix": {path: ["test_needs_posix"]}}

    with pytest.raises(_audit.PlatformMarkerAuditError, match="unexpected or misplaced"):
        _audit.audit_source_pair(path, source, source, fixture)
    plugin = (
        "MARKER_ENTRIES = (\n"
        f'    MarkerEntry("{path}::test_needs_posix", "posix_only", "POSIX-only behavior"),\n'
        ")\n"
    )
    targets = _audit.plugin_posix_targets(plugin)

    assert _audit.audit_source_pair(path, source, source, fixture, targets) == 1


# Fork-added tests that no CI job runs on purpose, with the reason.
_MANUAL_FORK_TESTS = {
    "tests/e2e_ui/windows/test_psmux_terminal_evidence.py": "writes browser evidence, gated by "
    "OMNIGENT_WINDOWS_EVIDENCE",
    "tests/terminals/test_real_claude_windows_capture.py": "needs an installed claude.exe, gated "
    "by OMNIGENT_REAL_CLAUDE_EXE",
    "tests/e2e/test_claude_native_host_process_limit_e2e.py": "upstream pick; the E2E Tests "
    "workflow runs tests/e2e",
    "tests/e2e/test_claude_sdk_cold_start_image_replay_e2e.py": "upstream pick; the E2E Tests "
    "workflow runs tests/e2e",
    "tests/e2e/test_copilot_compatible_provider_e2e.py": "upstream pick; the E2E Tests "
    "workflow runs tests/e2e",
    "tests/e2e/test_repl_resume_markup_args_e2e.py": "upstream pick; the E2E Tests "
    "workflow runs tests/e2e",
}
# Directories the broader Windows sweep runs whole.
_SWEPT_TEST_DIRECTORIES = ("tests/inner/", "tests/runtime/harnesses/")


def _selected_test_targets() -> set[str]:
    """Every test path a job passes to pytest, from the workflow, safe-pytest script and groups."""
    sources = [
        step.get("run", "")
        for job in _load_workflow()["jobs"].values()
        for step in job["steps"]
        if "pytest" in step.get("run", "") and "ruff check" not in step.get("run", "")
    ]
    sources.append((ROOT / "scripts" / "windows_safe_pytest.ps1").read_text(encoding="utf-8"))
    sources.append((CI / "release-test-groups.json").read_text(encoding="utf-8"))
    return {
        token.split("::")[0]
        for source in sources
        for token in re.findall(r"tests/[\w/.\-]+(?:::[\w\[\]\-.]+)?", source)
    }


def _upstream_test_files(sha: str) -> set[str]:
    return set(
        subprocess.check_output(
            ["git", "ls-tree", "-r", "--name-only", sha, "--", "tests"], cwd=ROOT, text=True
        ).split()
    )


def test_every_fork_added_test_file_is_selected_by_a_ci_job() -> None:
    """A fork test file outside every job runs nowhere, so its failures never surface.

    Fork-added means present now but absent from the upstream commit the fork builds on
    (its release profile target), so a new file needs no naming convention.
    """
    baseline = _audit.upstream_baseline(ROOT)
    upstream = _upstream_test_files(baseline.sha)
    current = {path.relative_to(ROOT).as_posix() for path in (ROOT / "tests").rglob("test_*.py")}
    selected = _selected_test_targets()
    unselected = sorted(
        path
        for path in current - upstream - set(_MANUAL_FORK_TESTS)
        if path not in selected and not path.startswith(_SWEPT_TEST_DIRECTORIES)
    )
    assert not unselected, f"fork test files no CI job runs (add them or allow-list): {unselected}"
    # Allow-listed upstream tests newer than the release may already be in a rolling target.
    assert set(_MANUAL_FORK_TESTS) <= current - _upstream_test_files(baseline.release_sha)
    assert not set(_MANUAL_FORK_TESTS) & selected
