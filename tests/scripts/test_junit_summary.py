"""The JUnit summary helper puts results and failures in the CI job log."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "junit_summary", ROOT / ".github" / "scripts" / "ci" / "junit-summary.py"
)
assert _spec is not None and _spec.loader is not None
junit_summary = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(junit_summary)

_REPORT = """<testsuites><testsuite>
<testcase classname="tests.a" name="ok"/>
<testcase classname="tests.a" name="skips"><skipped message="why"/></testcase>
<testcase classname="tests.a" name="breaks"><failure message="boom">trace line</failure></testcase>
<testcase classname="tests.a" name="errors"><error message="setup died"/></testcase>
</testsuite></testsuites>"""


def test_summary_counts_and_lists_each_failure(tmp_path: Path) -> None:
    report = tmp_path / "r.xml"
    report.write_text(_REPORT, encoding="utf-8")

    text, failed = junit_summary.summarize(report)

    assert failed
    assert "FAILED tests.a::breaks\nboom\ntrace line" in text
    assert "FAILED tests.a::errors\nsetup died" in text
    assert text.endswith("r.xml: 4 tests, 1 passed, 2 failed, 1 skipped")


def test_main_passes_a_clean_report_and_fails_a_missing_one(tmp_path: Path, capsys) -> None:
    clean = tmp_path / "clean.xml"
    clean.write_text(
        '<testsuite><testcase classname="c" name="ok"/></testsuite>', encoding="utf-8"
    )

    assert junit_summary.main([str(clean)]) == 0
    assert junit_summary.main([str(tmp_path / "missing.xml")]) == 1
    assert "no report was written" in capsys.readouterr().out
