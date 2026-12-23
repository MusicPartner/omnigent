"""Windows fork feature: the ``omni prerequisites`` command and the ``omni setup`` step."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from typing import Any

import click

from omnigent import windows_prerequisites as prerequisites

_COLUMNS = ("item", "status", "version", "required", "fix")


def format_table(statuses: list[prerequisites.PrerequisiteStatus]) -> str:
    """Render the status rows as a short aligned table."""
    rows = [_COLUMNS]
    for item in statuses:
        rows.append(
            (
                item.name,
                item.state,
                item.detected or "-",
                item.minimum or "-",
                item.hint or "-",
            )
        )
    widths = [max(len(row[column]) for row in rows) for column in range(len(_COLUMNS) - 1)]
    return "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=False))
        + "  "
        + row[-1]
        for row in rows
    )


def run_fixes(
    statuses: list[prerequisites.PrerequisiteStatus],
    *,
    assume_yes: bool,
    fixer: Callable[..., prerequisites.FixResult] | None = None,
    only_required: bool = False,
) -> list[prerequisites.FixResult]:
    """Fix required items outright and ask per optional item unless *assume_yes*."""
    fix = fixer or prerequisites.fix_prerequisite
    results = []
    for item in statuses:
        if not item.needs_attention or (only_required and not item.required):
            continue
        if not item.required and not assume_yes:
            if not click.confirm(f"Fix {item.name}? ({item.hint})", default=False):
                continue
        click.echo(f"Fixing {item.name}: {item.hint}")
        result = fix(item)
        click.echo(f"  {'ok' if result.success else 'failed'}: {result.message}")
        if not result.success and result.output_tail:
            click.echo(result.output_tail.rstrip(), err=True)
        results.append(result)
    return results


@click.command("prerequisites")
@click.option("--fix", "apply_fix", is_flag=True, help="Install or upgrade what is missing.")
@click.option("--yes", "-y", "assume_yes", is_flag=True, help="Fix optional items without asking.")
@click.option("--json", "as_json", is_flag=True, help="Print the status as JSON.")
def prerequisites_command(apply_fix: bool, assume_yes: bool, as_json: bool) -> None:
    """Check psmux, Git and the agent CLIs; with --fix, install or upgrade them as this user."""
    statuses = prerequisites.check_prerequisites()
    results: list[prerequisites.FixResult] = []
    if apply_fix:
        results = run_fixes(statuses, assume_yes=assume_yes)
        if results:
            statuses = prerequisites.check_prerequisites()
    if as_json:
        payload = {
            "prerequisites": [item.as_dict() for item in statuses],
            "fixes": [{"key": r.key, "success": r.success, "message": r.message} for r in results],
        }
        click.echo(json.dumps(payload, indent=2))
    else:
        click.echo(format_table(statuses))
    if any(item.required and item.needs_attention for item in statuses):
        raise SystemExit(1)


def run_setup_step() -> None:
    """Show required prerequisites that need attention and offer to fix them."""
    statuses = prerequisites.check_prerequisites(required_only=True)
    if not any(item.needs_attention for item in statuses):
        return
    click.echo("Prerequisites")
    click.echo(format_table(statuses))
    if sys.stdin.isatty() and click.confirm("Fix these now?", default=True):
        run_fixes(statuses, assume_yes=True, only_required=True)
    click.echo("Run `omni prerequisites` to also check the agent CLIs.")


def register_command(cli_group: Any) -> click.Command:
    """Add ``prerequisites`` to the root click group and return it."""
    cli_group.add_command(prerequisites_command)
    return prerequisites_command
