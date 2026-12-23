"""``scripts/fork_feature_tests.py``: whose tests run, and what loads beside them."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys

import pytest

from tests._helpers.fork_manifest import ROOT, present_features

_SCRIPT = ROOT / "scripts" / "fork_feature_tests.py"
_spec = importlib.util.spec_from_file_location("fork_feature_tests", _SCRIPT)
assert _spec is not None and _spec.loader is not None
runner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(runner)


@pytest.mark.parametrize(
    ("path", "source", "owner"),
    [
        ("tests/test_a.py", "from omnigent._fork import rotation\n", "connections"),
        # unattended declares policy_parity, so a test naming both is unattended's.
        (
            "tests/test_a.py",
            "from omnigent._fork import tool_events, unattended\n",
            "unattended",
        ),
        (
            "tests/test_a.py",
            "from omnigent._fork import rotation, request_secret\n",
            "spans: connections+secrets",
        ),
        ("tests/test_a.py", 'M = "omnigent._fork.loop_guard_polling"\n', "policy_rules"),
        ("tests/test_windows_a.py", "import omnigent.runner.app\n", "windows"),
        ("tests/test_a.py", "import omnigent.model_routes\n", "infrastructure"),
        ("tests/test_a_fork.py", "import omnigent.runner.app\n", "unassigned"),
    ],
)
def test_a_test_belongs_to_the_feature_it_names(path: str, source: str, owner: str) -> None:
    assert runner.owner_of(path, source) == owner


def test_present_features_follows_declared_dependencies() -> None:
    assert present_features("unattended") >= {"unattended", "copilot", "policy_parity", "windows"}
    assert present_features("secrets") == {"secrets", "central_settings", "infrastructure"}


_PROBE = """
import fork_feature_tests
from omnigent._fork import patches
from omnigent._fork.copilot_login import register
print(sorted({patch.factory.__module__ for patch in patches.PATCHES}))
"""


def test_only_present_features_register_patches() -> None:
    """The named import stands for a seam that pulls in an absent feature's topic."""
    env = {
        **os.environ,
        runner.PRESENT_ENV: "infrastructure,secrets,central_settings",
        "PYTHONPATH": str(_SCRIPT.parent),
    }
    result = subprocess.run(
        [sys.executable, "-c", _PROBE],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=ROOT,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    loaded = result.stdout.strip().splitlines()[-1]
    assert "credentials_fail_closed" in loaded
    assert "_fork.windows_" not in loaded and "_fork.copilot_login" not in loaded


@pytest.mark.parametrize(
    ("output", "summary"),
    [
        ("...\n2 failed, 5 passed in 3.21s (0:00:03)\n", "2 failed, 5 passed in 3.21s (0:00:03)"),
        # Stacks dumped at exit follow the result.
        ("==== 1 passed in 0.5s ====\n\n--- thread stacks ---\n  run()\n", "1 passed in 0.5s"),
        ("Traceback (most recent call last):\n  File x\n", "no pytest summary, exit 3"),
    ],
)
def test_the_result_line_is_pytests_summary(output: str, summary: str) -> None:
    assert runner.summary_line(output, 3) == summary
