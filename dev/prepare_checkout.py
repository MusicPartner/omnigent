"""Prepare a fresh clone or git worktree for development (`just prepare-checkout`).

Standard library only, so it runs before this checkout has an environment.
Steps: Windows git settings, this checkout's own venv, pnpm packages, hooks.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WINDOWS_GIT_CONFIG = (("core.autocrlf", "false"), ("core.longpaths", "true"))


def pnpm_command(which=shutil.which) -> list[str] | None:
    """Return the argv prefix that runs pnpm, through corepack when pnpm is not on PATH."""
    # Full paths: on Windows these are .cmd shims that CreateProcess cannot find by name.
    if pnpm := which("pnpm"):
        return [pnpm]
    if corepack := which("corepack"):
        return [corepack, "pnpm"]
    return None


def venv_python(root: Path, windows: bool) -> Path:
    """Path of the interpreter inside this checkout's own virtual environment."""
    return root / ".venv" / ("Scripts/python.exe" if windows else "bin/python")


def git_config_changes(current: dict[str, str | None]) -> list[tuple[str, str]]:
    """Settings from WINDOWS_GIT_CONFIG whose current local value differs."""
    return [(k, v) for k, v in WINDOWS_GIT_CONFIG if (current.get(k) or "").lower() != v]


def plan_recheckout(changed: bool, tree_dirty: bool) -> str:
    """Decide the line-ending step: "none", "skip-dirty" (warn only) or "recheckout"."""
    if not changed:
        return "none"
    return "skip-dirty" if tree_dirty else "recheckout"


def hooks_missing(git_dir: Path) -> list[str]:
    """Names of the hooks pre-commit installs that are absent from ``git_dir/hooks``."""
    return [n for n in ("pre-commit", "pre-push") if not (git_dir / "hooks" / n).is_file()]


def _run(argv: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=ROOT, **kw)


def _git(*args: str) -> str:
    out = _run(["git", *args], capture_output=True, text=True)
    return out.stdout.strip()


def _step(label: str, argv: list[str], summary: list[str], env=None) -> bool:
    print(f"==> {label}", flush=True)
    ok = _run(argv, env=env).returncode == 0
    summary.append(f"{'ok  ' if ok else 'FAIL'} {label}")
    return ok


def _configure_windows_git(summary: list[str]) -> None:
    current = {k: _git("config", "--local", "--get", k) or None for k, _ in WINDOWS_GIT_CONFIG}
    for key, value in git_config_changes(current):
        _run(["git", "config", "--local", key, value], check=True)

    # Config is shared; inspect this worktree for CRLF left by an earlier checkout.
    entries = _run(["git", "ls-files", "-v", "--eol", "-z"], capture_output=True, check=True)
    paths = []
    for entry in entries.stdout.split(b"\0"):
        metadata, _, path = entry.partition(b"\t")
        fields = metadata.split()
        if fields[:3] == [b"H", b"i/lf", b"w/crlf"] and b"eol=crlf" not in fields:
            paths.append(path)

    # Compare against the index with CRLF conversion, so only real edits block the rewrite.
    dirty = bool(paths) and bool(
        _run(
            [
                "git",
                "-c",
                "core.autocrlf=input",
                "status",
                "--porcelain",
                "--untracked-files=normal",
            ],
            capture_output=True,
            check=True,
        ).stdout
    )
    action = plan_recheckout(bool(paths), dirty)
    if action == "recheckout":
        # Even --force skips files whose timestamps still match the index.
        for path in paths:
            os.utime(ROOT / os.fsdecode(path), (0, 0))
        _run(
            ["git", "-c", "core.eol=lf", "checkout-index", "--force", "-u", "-z", "--stdin"],
            input=b"\0".join(paths) + b"\0",
            check=True,
        )
        summary.append("ok   git: autocrlf=false, longpaths=true, re-checked out (LF)")
    elif action == "skip-dirty":
        print("warning: the tree has changes; files were not rewritten.", file=sys.stderr)
        print("  Commit or stash, then run `just prepare-checkout` again.", file=sys.stderr)
        summary.append("warn git: settings applied, files not re-checked out (tree has changes)")
    else:
        summary.append("ok   git: settings already in place")


def main() -> int:
    windows = os.name == "nt"
    summary: list[str] = []
    print(f"Preparing {ROOT}")
    if windows:
        _configure_windows_git(summary)

    # Drop an inherited VIRTUAL_ENV so uv syncs this checkout's .venv, not another's.
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    env["UV_PROJECT_ENVIRONMENT"] = str(ROOT / ".venv")
    env.setdefault("OMNIGENT_SKIP_WEB_UI", "true")
    ok = _step(
        "uv sync --extra all --group dev",
        ["uv", "sync", "--extra", "all", "--group", "dev"],
        summary,
        env,
    )

    pnpm = pnpm_command()
    if pnpm is None:
        summary.append("FAIL pnpm: neither pnpm nor corepack found on PATH")
        ok = False
    else:
        ok = (
            _step(
                "pnpm install --frozen-lockfile", [*pnpm, "install", "--frozen-lockfile"], summary
            )
            and ok
        )

    git_dir = Path(_git("rev-parse", "--git-common-dir") or ".git")
    git_dir = git_dir if git_dir.is_absolute() else ROOT / git_dir
    if hooks_missing(git_dir):
        py = str(venv_python(ROOT, windows))
        ok = _step("pre-commit install", [py, "-m", "pre_commit", "install"], summary, env) and ok
    else:
        summary.append("ok   hooks already installed")

    print("\nSummary")
    for line in summary:
        print(f"  {line}")
    return 0 if ok and not any(s.startswith("FAIL") for s in summary) else 1


if __name__ == "__main__":
    sys.exit(main())
