"""Scan an upstream release delta for Windows impact before merging it into the fork.

Read-only: it runs ``git`` against the two release refs and the fork head and writes one
Markdown report. Every finding is a review prompt, not a verdict; the integrator records a
disposition for each in the Windows impact ledger.

Usage (from the repository root, standard library only):
    python -I .claude/skills/omnigent-release-integration/scripts/upstream-delta-scan.py \
        --previous refs/upstream-release/v0.23.0 --target refs/upstream-release/v0.24.0 \
        --out ../_evidence/<topic>/upstream-delta.md
"""

from __future__ import annotations

import argparse
import collections
import re
import subprocess
import sys
from pathlib import Path

# Added source lines matching these patterns need a Windows answer. Keep each pattern narrow.
CATEGORIES: dict[str, list[str]] = {
    "posix-filesystem": [
        r"\bO_NOFOLLOW\b",
        r"\bO_DIRECTORY\b",
        r"\bdir_fd\b",
        r"supports_dir_fd",
        r"\bmkfifo\b",
        r"\bos\.link\(|hardlink_to",
        r"\bst_nlink\b",
        r"\bchmod\(|0o[0-7]{3}",
        r"\bgete?uid\(|\bgetgid\(|\bpwd\b\.|\bgrp\b\.",
        r"\bfcntl\b|\btermios\b|\bimport pty\b|\bresource\b\.",
    ],
    "links": [r"symlink_to|os\.symlink|is_symlink|readlink|islink"],
    "process-and-signals": [
        r"\bos\.fork\(|\bkillpg\b|\bsetsid\b|start_new_session|preexec_fn",
        r"signal\.SIG(KILL|TERM|HUP|CHLD|USR1|USR2|PIPE|INT)\b",
        r"\bsend_signal\(|\bos\.kill\(|terminate_tree|kill_tree",
    ],
    "lifecycle": [
        r"def (a?close|shutdown|disconnect|_force_close\w*|stop\w*|terminate\w*|cleanup\w*)\(",
        r"asyncio\.shield|create_task\(",
    ],
    "shell-and-paths": [
        r"[\"']/bin/(ba)?sh[\"']|[\"'](ba)?sh[\"'],\s*[\"']-c[\"']|shell=True|which\([\"'](ba)?sh[\"']\)",
        r"[\"']/tmp\b|[\"']/dev/null|[\"']/usr/|[\"']/proc/",
        r"expanduser\(|[\"']~",
        r"f[\"'][^\"']*\{[^}]+\}:\{[^}]+\}",  # a ':' between placeholders may become a file name
    ],
    "terminals": [r"\btmux\b|\bpexpect\b|\bpyte\b"],
    "sandbox": [r"bwrap|seatbelt|windows_jobobject|_SPAWN_WRAP_BACKENDS|SandboxPolicy\("],
    "platform-checks": [r"os\.name\s*[!=]=|sys\.platform|IS_WINDOWS|IS_POSIX|IS_LINUX"],
}
COMPILED = {name: [re.compile(p) for p in patterns] for name, patterns in CATEGORIES.items()}
SOURCE_SUFFIXES = (".py",)
MAX_HITS_PER_FILE = 6


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout


def tracked(ref: str) -> set[str]:
    return set(git("ls-tree", "-r", "--name-only", ref).splitlines())


def changed_files(previous: str, target: str) -> list[tuple[str, str]]:
    rows = []
    for line in git("diff", "--name-status", "-M", previous, target).splitlines():
        parts = line.split("\t")
        rows.append((parts[0][0], parts[-1]))
    return rows


def added_lines(previous: str, target: str) -> dict[str, list[tuple[int, str]]]:
    """Added lines per Python file under omnigent/ and tests/, from one diff."""
    lines: dict[str, list[tuple[int, str]]] = collections.defaultdict(list)
    path, number = "", 0
    diff = git("diff", "-U0", "-M", previous, target, "--", "omnigent/*.py", "tests/*.py")
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else ""
        elif raw.startswith("@@"):
            match = re.search(r"\+(\d+)", raw)
            number = int(match.group(1)) if match else 0
        elif raw.startswith("+") and path:
            lines[path].append((number, raw[1:]))
            number += 1
    return lines


def count_tests(ref: str) -> dict[str, int]:
    """Test functions per test file at *ref*, from one ``git grep``."""
    result = subprocess.run(
        ["git", "grep", "-c", "-E", r"^\s*(async\s+)?def test_", ref, "--", "tests/*.py"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    counts: dict[str, int] = {}
    for line in result.stdout.splitlines():
        name, _, count = line.rpartition(":")
        counts[name.split(":", 1)[1]] = int(count)
    return counts


def patch_targets(fork: str) -> dict[str, list[str]]:
    targets: dict[str, list[str]] = collections.defaultdict(list)
    pattern = re.compile(r'Patch\(\s*([\w.]+|"[\w.]+"|f"[^"]+")\s*,\s*"([\w.]+)"', re.S)
    for path in git("ls-tree", "-r", "--name-only", fork, "omnigent/_fork/").splitlines():
        text = git("show", f"{fork}:{path}")
        aliases = dict(re.findall(r'^(_[A-Z]+)\s*=\s*"([\w.]+)"', text, re.M))
        for module, attr in pattern.findall(text):
            module = module.strip('"')
            if module.startswith('f"'):
                for name, value in aliases.items():
                    module = module.replace("{" + name + "}", value)
                module = module[2:]  # the closing quote is already stripped
            targets[aliases.get(module, module)].append(attr)
    return targets


def module_path(module: str) -> str:
    return module.replace(".", "/") + ".py"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--previous", required=True, help="previous upstream release ref")
    parser.add_argument("--target", required=True, help="target upstream release ref")
    parser.add_argument("--fork", default="HEAD", help="fork ref before the merge")
    parser.add_argument("--out", required=True, help="Markdown report path")
    args = parser.parse_args()

    files = changed_files(args.previous, args.target)
    by_status = collections.Counter(status for status, _ in files)
    added_modules = [
        p for s, p in files if s == "A" and p.startswith("omnigent/") and p.endswith(".py")
    ]
    tests_before, tests_after = count_tests(args.previous), count_tests(args.target)
    before, after = sum(tests_before.values()), sum(tests_after.values())

    hits: dict[str, dict[str, list[str]]] = collections.defaultdict(
        lambda: collections.defaultdict(list)
    )
    for path, lines in added_lines(args.previous, args.target).items():
        if not path.endswith(SOURCE_SUFFIXES):
            continue
        for number, text in lines:
            for category, patterns in COMPILED.items():
                if any(p.search(text) for p in patterns):
                    hits[category][path].append(f"{number}: {text.strip()[:140]}")

    previous_files = tracked(args.previous)
    fork_touched = {
        p
        for p in git("diff", "--name-only", args.previous, args.fork).splitlines()
        if p in previous_files
    }
    delta_paths = {p for _, p in files}
    overlap = sorted(fork_touched & delta_paths)
    targets = patch_targets(args.fork)
    patched_changed = sorted(
        (module, attrs) for module, attrs in targets.items() if module_path(module) in delta_paths
    )
    deps = git("diff", args.previous, args.target, "--", "pyproject.toml")
    dep_lines = [
        line
        for line in deps.splitlines()
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    ]
    workflows = sorted(p for _, p in files if p.startswith(".github/workflows/"))

    out: list[str] = [
        f"# Upstream delta scan: {args.previous} -> {args.target}",
        "",
        f"Fork ref: `{args.fork}`. Files changed: {len(files)} "
        f"({', '.join(f'{k} {v}' for k, v in sorted(by_status.items()))}).",
        "",
        "Every item below needs a disposition in the Windows impact ledger: works as is, "
        "needs a Windows transport (registry wrapper or leaf), upstream refuses on Windows "
        "(support limit), POSIX-only test (marker registry with reason), or unknown (run it "
        "on native Windows).",
        "",
        "## Size and CI budget",
        "",
        f"- Test functions under `tests/`: {before} -> {after} ({after - before:+d}, "
        f"{(after - before) * 100 // max(before, 1):+d}%). Scale the last green Windows sweep "
        "time by this and compare it with the job `timeout-minutes`.",
        f"- New modules under `omnigent/`: {len(added_modules)}.",
        "",
        "## New modules (each is a feature to classify)",
        "",
        *[f"- `{p}`" for p in added_modules],
        "",
        "## Platform-sensitive additions",
        "",
    ]
    for category in CATEGORIES:
        paths = hits.get(category, {})
        out.append(
            f"### {category} ({sum(len(v) for v in paths.values())} lines in {len(paths)} files)"
        )
        out.append("")
        for path in sorted(paths):
            lines = paths[path]
            out.append(f"- `{path}` ({len(lines)})")
            out.extend(f"  - {line}" for line in lines[:MAX_HITS_PER_FILE])
        out.append("")
    out += [
        "## Fork intersection",
        "",
        "Modules with registry patches that upstream changed (review behaviour, not only the "
        "wrapped function's fingerprint; callers and lifecycle may have moved):",
        "",
        *[f"- `{m}`: {', '.join(sorted(set(a)))}" for m, a in patched_changed],
        "",
        f"Fork-edited upstream files that upstream also changed ({len(overlap)}):",
        "",
        *[f"- `{p}`" for p in overlap],
        "",
        "## Dependencies and workflows",
        "",
        "`pyproject.toml` changes (look for `sys_platform` markers and Windows-only packages):",
        "",
        "```",
        *dep_lines[:80],
        "```",
        "",
        "Changed workflows:",
        "",
        *[f"- `{p}`" for p in workflows],
        "",
    ]
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text("\n".join(out) + "\n", encoding="utf-8")
    print(
        f"wrote {args.out}: {len(files)} files, {len(added_modules)} new modules, "
        f"{sum(len(v) for c in hits.values() for v in c.values())} flagged lines, "
        f"{len(patched_changed)} patched modules changed, {len(overlap)} overlaps"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
