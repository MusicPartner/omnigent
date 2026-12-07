#!/usr/bin/env python3
"""Print a pytest JUnit report as a summary line plus every failure, for the job log."""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

_BAD = ("failure", "error")


def summarize(path: Path) -> tuple[str, bool]:
    """Return the log text for one JUnit file and whether it holds a failing test."""
    root = ET.parse(path).getroot()
    counts = {"tests": 0, "failed": 0, "skipped": 0}
    details: list[str] = []
    for case in root.iter("testcase"):
        counts["tests"] += 1
        bad = next((child for tag in _BAD if (child := case.find(tag)) is not None), None)
        if bad is not None:
            counts["failed"] += 1
            name = f"{case.get('classname', '')}::{case.get('name', '')}"
            body = (bad.get("message") or "") + "\n" + (bad.text or "")
            details.append(f"FAILED {name}\n{body.strip()}\n")
        elif case.find("skipped") is not None:
            counts["skipped"] += 1
    passed = counts["tests"] - counts["failed"] - counts["skipped"]
    summary = (
        f"{path.name}: {counts['tests']} tests, {passed} passed, "
        f"{counts['failed']} failed, {counts['skipped']} skipped"
    )
    return "\n".join([*details, summary]), counts["failed"] > 0


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: junit-summary.py REPORT.xml...", file=sys.stderr)
        return 2
    failed = False
    for name in argv:
        path = Path(name)
        if not path.is_file():
            print(f"{path.name}: no report was written (the run ended before pytest finished)")
            failed = True
            continue
        text, bad = summarize(path)
        print(text)
        failed = failed or bad
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
