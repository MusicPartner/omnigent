"""Contracts of the fork release workflow and its helper scripts."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import zipfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CI = ROOT / ".github" / "scripts" / "ci"
WINDOWS_FIXTURE = CI / "fixtures" / "windows-bundle.e1714.json"
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "fork-release-ci.yml"
# The one branch rule every fork gate uses; it also holds on pull requests (base branch).
BRANCH_GATE = "${{ startsWith(github.base_ref || github.ref_name, 'windows-parity/') }}"


def _load_workflow() -> dict:
    return yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def _load_script(name: str, filename: str):
    specification = importlib.util.spec_from_file_location(name, CI / filename)
    assert specification is not None and specification.loader is not None
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


_wheel_verifier = _load_script("verify_windows_wheel", "verify-windows-wheel.py")
_bundle_assembler = _load_script("assemble_windows_bundle", "assemble-windows-bundle.py")
_fork_tests = _load_script("fork_test_files", "fork-test-files.py")


def test_a_new_fork_test_file_is_listed_without_naming_it(tmp_path: Path) -> None:
    def commit(*paths: str) -> str:
        for path in paths:
            (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / path).write_text(path, encoding="utf-8")
        identity = ("-c", "user.name=Example", "-c", "user.email=example@example.com")
        for command in (
            ("add", "."),
            (*identity, "commit", "--quiet", "--no-verify", "--message", "files"),
        ):
            subprocess.run(["git", *command], cwd=tmp_path, check=True)
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=tmp_path, text=True
        ).strip()

    subprocess.run(["git", "init", "--quiet"], cwd=tmp_path, check=True)
    release = commit("tests/test_upstream.py")
    not_run = sorted(_fork_tests.NOT_RUN)[0]
    browser = f"{_fork_tests.BROWSER_TESTS}test_page.py"
    commit("tests/server/test_new.py", "tests/helper.py", not_run, browser)

    assert _fork_tests.fork_test_files(tmp_path, release) == ["tests/server/test_new.py"]


def test_the_named_upstream_tests_exist_in_the_release_the_fork_builds_on() -> None:
    """A test the fork added itself, or one upstream removed, does not belong in the list."""
    listed = subprocess.check_output(
        ["git", "ls-tree", "-r", "--name-only", _fork_tests.UPSTREAM_RELEASE, "tests/"],
        cwd=ROOT,
        text=True,
    ).splitlines()
    assert set(_fork_tests.UPSTREAM_TESTS) <= set(listed)


def test_both_platforms_run_the_generated_list() -> None:
    jobs = _load_workflow()["jobs"]
    safe_script = (ROOT / "scripts" / "windows_safe_pytest.ps1").read_text(encoding="utf-8")
    assert "fork-test-files.py" in safe_script
    for job, name, command in (
        ("fork-tests-linux", "Fork tests", "fork-test-files.py"),
        ("windows-seams", "Upstream-compatibility seam regressions", "windows_safe_pytest.ps1"),
    ):
        steps = {step["name"]: step for step in jobs[job]["steps"]}
        assert command in steps[name]["run"]
        assert steps["Check out repo"]["with"]["fetch-depth"] == "0"


def test_every_windows_test_file_runs_in_exactly_one_part() -> None:
    jobs = _load_workflow()["jobs"]
    safe_script = (ROOT / "scripts" / "windows_safe_pytest.ps1").read_text(encoding="utf-8")
    listed = [
        *_fork_tests.fork_test_files(ROOT, _fork_tests.UPSTREAM_RELEASE),
        *_fork_tests.UPSTREAM_TESTS,
    ]
    folders = ["tests/inner", "tests/runtime/harnesses"]
    swept = _fork_tests.folder_files(ROOT, folders)

    def seam_part(shard: int, shards: int) -> list[str]:
        return _fork_tests.shard_files(listed, shard, shards)

    def broader_part(shard: int, shards: int) -> list[str]:
        targets = _fork_tests.folder_shard_arguments(ROOT, folders, shard, shards)
        assert targets[: len(folders)] == folders
        ignored = {target.removeprefix("--ignore=") for target in targets[len(folders) :]}
        return [path for path in swept if path not in ignored]

    for job, name, files, part, command in (
        (
            "windows-seams",
            "Upstream-compatibility seam regressions",
            listed,
            seam_part,
            "-Shard ${{ matrix.shard }} -Shards ${{ strategy.job-total }}",
        ),
        (
            "windows-broader",
            "Broader Windows unit sweep",
            swept,
            broader_part,
            '--shard "${{ matrix.shard }}/${{ strategy.job-total }}" ' + " ".join(folders),
        ),
    ):
        shards = [int(shard) for shard in jobs[job]["strategy"]["matrix"]["shard"]]
        assert shards == list(range(1, len(shards) + 1))
        run = [path for shard in shards for path in part(shard, len(shards))]
        assert len(set(files)) == len(files)
        assert sorted(run) == sorted(files)
        step = next(step for step in jobs[job]["steps"] if step["name"] == name)
        assert command in step["run"]
        script = safe_script if job == "windows-seams" else step["run"]
        assert '"@$testList"' in script
    assert 'fork-test-files.py --shard "$Shard/$Shards" |' in safe_script


def test_a_part_that_does_not_exist_is_refused() -> None:
    """An empty list would make pytest run the whole suite."""
    for shard, shards in ((0, 2), (3, 2), (3, 3)):
        with pytest.raises(ValueError):
            _fork_tests.shard_files(["tests/test_a.py", "tests/test_b.py"], shard, shards)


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


def test_maintenance_gates_are_branch_scoped_and_cover_real_cli_entrypoints() -> None:
    workflow = _load_workflow()
    steps = workflow["jobs"]["terminal-preparation-contracts"]["steps"]
    gate = next(
        step
        for step in steps
        if step.get("name") == "Verify maintenance tooling and boundary contracts"
    )
    assert gate["if"] == BRANCH_GATE
    assert gate["shell"] == "bash" and "continue-on-error" not in gate
    for test_path in (
        "tests/scripts/test_web_checkout_eol.py",
        "tests/scripts/test_windows_bundle_provenance.py",
        "tests/e2e/test_windows_bundle_provenance_e2e.py",
        "tests/scripts/test_windows_desktop_provenance.py",
        "tests/e2e/test_windows_desktop_provenance_e2e.py",
        "tests/runner/test_routing.py",
        "tests/runner/transports/ws_tunnel/test_transport.py",
    ):
        assert test_path in gate["run"]


def test_relay_gate_runs_the_status_fallback_and_reader_cases() -> None:
    workflow = _load_workflow()
    steps = workflow["jobs"]["terminal-preparation-contracts"]["steps"]
    gate = next(
        step
        for step in steps
        if step.get("name") == "Verify approved relay capability and reader safety"
    )
    assert gate["if"] == BRANCH_GATE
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
        "(startsWith(github.base_ref || github.ref_name, 'windows-parity/')) }}"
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
        assert gate["if"] == (BRANCH_GATE)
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


def _write_wheel(path: Path, *, include_ui: bool = True) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        if include_ui:
            archive.writestr("omnigent/server/static/web-ui/index.html", "<main />")
            archive.writestr("omnigent/server/static/web-ui/app.js", "boot()")
        archive.writestr(
            "omnigent-0.20.0.dist-info/entry_points.txt",
            "[console_scripts]\nomni = omnigent.cli:main\nomnigent = omnigent.cli:main\n",
        )


def test_wheel_verifier_preserves_ui_and_console_entrypoint_checks(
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


def test_wheel_verifier_rejects_a_missing_web_ui(tmp_path: Path) -> None:
    _write_wheel(tmp_path / "omnigent-0.20.0-py3-none-any.whl", include_ui=False)
    with pytest.raises(_wheel_verifier.WheelVerificationError, match="web UI bundle missing"):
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
        assert step["if"] == BRANCH_GATE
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
    assert step["if"] == BRANCH_GATE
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
