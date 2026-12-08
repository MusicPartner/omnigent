"""Fork feature: the ``omni features`` command for a host's runner release flags.

Runner-owned release flags are read from the host machine's own ``OMNIGENT_FEATURES``,
which the host forwards to its runners. This command lists the flags the installed
version knows and edits that variable, validated against the ``Feature`` enum, so a
typo or a flag from a newer build cannot break the host at startup.
"""

from __future__ import annotations

import contextlib
import dataclasses
import importlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import click

from omnigent._platform import IS_WINDOWS
from omnigent.server.feature_flags import (
    FEATURE_DEFINITIONS,
    FEATURES_ENV_VAR,
    Feature,
    FeatureDefinition,
    FeatureIntent,
    resolve_feature_flags,
)

RUNNER_OWNER = "runner"
_USER_ENVIRONMENT_KEY = "Environment"
_HWND_BROADCAST = 0xFFFF
_WM_SETTINGCHANGE = 0x001A
_SMTO_ABORTIFHUNG = 0x0002
_RESTART_COMMANDS = ("omni host stop", "omni host")
_SOURCE_PROCESS = "process environment"
_SOURCE_USER = "Windows user environment"
# A `-name` disable must reach the command as an argument, not an unknown option.
_DISABLE_NAMES = {"ignore_unknown_options": True}


@dataclass(frozen=True)
class FeatureRow:
    """One release flag as seen from this machine."""

    definition: FeatureDefinition
    intent: FeatureIntent
    sources: tuple[str, ...]
    effective: bool | None  # Runner-owned flags only; others have no host effect.

    def as_dict(self) -> dict[str, Any]:
        """Return the JSON form of this row."""
        return {
            "name": self.definition.feature.value,
            "owner": self.definition.owner,
            "default": self.definition.default_enabled,
            "set": self.intent.value,
            "sources": list(self.sources),
            "effective_for_runners": self.effective,
            "description": self.definition.description,
        }


def split_names(raw: str) -> list[str]:
    """Split a comma-separated feature list, dropping blanks."""
    return [name.strip() for name in raw.split(",") if name.strip()]


def runner_flag_names() -> list[str]:
    """Return the names of every runner-owned release flag, sorted."""
    return sorted(
        definition.feature.value
        for definition in FEATURE_DEFINITIONS
        if definition.owner == RUNNER_OWNER
    )


# ── Windows user environment ─────────────────────────────────────


def _load_winreg() -> Any:
    # Type checks run for Linux, where winreg has no attributes; load it by name.
    return importlib.import_module("winreg")


def read_user_environment_value() -> str | None:
    """Return the user-level ``OMNIGENT_FEATURES`` from ``HKCU\\Environment``, if any."""
    if not IS_WINDOWS:
        return None
    winreg = _load_winreg()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _USER_ENVIRONMENT_KEY) as key:
            value, _kind = winreg.QueryValueEx(key, FEATURES_ENV_VAR)
    except OSError:
        return None
    return value if isinstance(value, str) else None


def broadcast_environment_change() -> None:
    """Tell running programs (Explorer, new terminals) the user environment changed."""
    import ctypes

    result = ctypes.c_ulong()
    windll: Any = getattr(ctypes, "windll")  # noqa: B009 - absent on Linux type checks
    windll.user32.SendMessageTimeoutW(
        _HWND_BROADCAST,
        _WM_SETTINGCHANGE,
        0,
        _USER_ENVIRONMENT_KEY,
        _SMTO_ABORTIFHUNG,
        5000,
        ctypes.byref(result),
    )


def write_user_environment_value(value: str) -> None:
    """Write (or, for an empty *value*, delete) the user-level ``OMNIGENT_FEATURES``."""
    winreg = _load_winreg()
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, _USER_ENVIRONMENT_KEY, 0, winreg.KEY_SET_VALUE
    ) as key:
        if value:
            winreg.SetValueEx(key, FEATURES_ENV_VAR, 0, winreg.REG_SZ, value)
        else:
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteValue(key, FEATURES_ENV_VAR)
    broadcast_environment_change()


# ── Listing ──────────────────────────────────────────────────────


def _intents(raw: str) -> dict[Feature, FeatureIntent]:
    """Return the intent each known name in *raw* asks for; unknown names are skipped."""
    intents: dict[Feature, FeatureIntent] = {}
    for name in split_names(raw):
        try:
            feature = Feature(name.removeprefix("-"))
        except ValueError:
            continue
        if name.startswith("-"):
            intents[feature] = FeatureIntent.OFF
        elif intents.get(feature) is not FeatureIntent.OFF:
            intents[feature] = FeatureIntent.ON
    return intents


def unknown_names(raw: str) -> list[str]:
    """Return the names in *raw* that make the host fail at startup."""
    unknown = []
    for name in split_names(raw):
        try:
            resolve_feature_flags({FEATURES_ENV_VAR: name})
        except ValueError:
            unknown.append(name)
    return unknown


def effective_value(process_value: str | None, user_value: str | None) -> str:
    """Return the value a host started here forwards: the process's, else the user's."""
    return process_value if process_value is not None else (user_value or "")


@dataclass(frozen=True)
class RunningHost:
    """A host daemon running on this machine and the flags its process uses."""

    pid: int
    value: str | None  # None when its environment could not be read.


def find_running_host() -> RunningHost | None:
    """Return the newest live host daemon on this machine, or ``None`` when none runs.

    Uses the registry ``omni host stop`` uses, then reads the daemon's own
    environment: the value its runners get, whatever the saved one says.
    """
    import psutil

    from omnigent.cli import _list_daemon_records
    from omnigent.host.daemon_lifecycle import record_owner_is_live

    for record in _list_daemon_records():
        if not record_owner_is_live(record):
            continue
        try:
            environ = psutil.Process(record.pid).environ()
        except (psutil.Error, OSError):
            return RunningHost(record.pid, None)
        return RunningHost(record.pid, environ.get(FEATURES_ENV_VAR, ""))
    return None


def host_mismatch_warning(host: RunningHost | None, saved: str | None) -> str | None:
    """Warn when the running host's flags differ from the saved ones."""
    if host is None or host.value is None or host.value == (saved or ""):
        return None
    return (
        f"the running host (pid {host.pid}) uses {FEATURES_ENV_VAR}="
        f"{host.value or '(unset)'}, not the saved {saved or '(unset)'}; "
        "restart it from a new terminal: " + ", then ".join(_RESTART_COMMANDS) + "."
    )


def build_rows(
    process_value: str | None, user_value: str | None, *, host_value: str | None = None
) -> list[FeatureRow]:
    """Describe every release flag for this machine's environment.

    The effect on runners follows *host_value* (a running host's own value) when
    given, else the value a host started here would forward.
    """
    effective_raw = (
        host_value if host_value is not None else effective_value(process_value, user_value)
    )
    unknown = set(unknown_names(effective_raw))
    resolvable = ",".join(name for name in split_names(effective_raw) if name not in unknown)
    flags = resolve_feature_flags({FEATURES_ENV_VAR: resolvable})
    layers = (
        (_SOURCE_PROCESS, _intents(process_value or "")),
        (_SOURCE_USER, _intents(user_value or "")),
    )
    rows = []
    for definition in sorted(FEATURE_DEFINITIONS, key=lambda item: item.feature.value):
        feature = definition.feature
        sources = tuple(label for label, intents in layers if feature in intents)
        rows.append(
            FeatureRow(
                definition=definition,
                intent=flags.intent(feature),
                sources=sources,
                effective=flags.enabled(feature) if definition.owner == RUNNER_OWNER else None,
            )
        )
    return rows


def _state(value: bool | None) -> str:
    return "-" if value is None else ("on" if value else "off")


def format_table(rows: list[FeatureRow]) -> str:
    """Render the rows as an aligned table."""
    header = ("flag", "owner", "default", "set", "where set", "running host")
    body = [
        (
            row.definition.feature.value,
            row.definition.owner,
            _state(row.definition.default_enabled),
            "-" if row.intent is FeatureIntent.AUTOMATIC else row.intent.value,
            ", ".join(row.sources) or "-",
            _state(row.effective),
        )
        for row in rows
    ]
    widths = [max(len(line[column]) for line in [header, *body]) for column in range(len(header))]
    return "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(line, widths, strict=True)).rstrip()
        for line in [header, *body]
    )


# ── Editing ──────────────────────────────────────────────────────


def parse_names(raw_arguments: tuple[str, ...], *, stored: str, allow_stored: bool) -> list[str]:
    """Validate requested names against the ``Feature`` enum.

    A ``-name`` disable is kept as written. With *allow_stored*, a name already in
    *stored* is accepted even when this version no longer knows it, so a stale entry
    can be removed.

    :raises click.ClickException: When a name is unknown, listing the runner flags.
    """
    stored_names = {name.removeprefix("-") for name in split_names(stored)}
    names = [name for argument in raw_arguments for name in split_names(argument)]
    if not names:
        raise click.ClickException("Give at least one flag name.")
    unknown = []
    for name in names:
        bare = name.removeprefix("-")
        if bare in {feature.value for feature in Feature}:
            continue
        if allow_stored and bare in stored_names:
            continue
        unknown.append(name)
    if unknown:
        raise click.ClickException(
            f"Unknown flag(s): {', '.join(unknown)}. "
            f"Valid runner flags: {', '.join(runner_flag_names())}."
        )
    return names


def ownership_warnings(names: list[str]) -> list[str]:
    """Warn about names whose owner is not the runner: a host setting has no effect on them."""
    owners = {definition.feature.value: definition.owner for definition in FEATURE_DEFINITIONS}
    warnings = []
    for name in names:
        owner = owners.get(name.removeprefix("-"))
        if owner is not None and owner != RUNNER_OWNER:
            warnings.append(
                f"{name.removeprefix('-')} is owned by the {owner}; setting it on a host "
                f"has no {owner} effect (set it in the {owner}'s OMNIGENT_FEATURES instead)."
            )
    return warnings


def apply_changes(stored: str, names: list[str], *, remove: bool) -> str:
    """Return *stored* with *names* set (or, with *remove*, dropped), keeping other entries."""
    touched = {name.removeprefix("-") for name in names}
    kept = [name for name in split_names(stored) if name.removeprefix("-") not in touched]
    if not remove:
        # Dedupe while keeping the order the user gave.
        kept.extend(dict.fromkeys(names))
    return ",".join(kept)


def _export_line(value: str) -> str:
    if not value:
        return f"unset {FEATURES_ENV_VAR}"
    return f'export {FEATURES_ENV_VAR}="{value}"'


def _stored_value(environ: Mapping[str, str]) -> str:
    """Return the value the edit starts from: the Windows user variable, else the process's."""
    if IS_WINDOWS:
        return read_user_environment_value() or ""
    return environ.get(FEATURES_ENV_VAR, "")


def _edit(raw_arguments: tuple[str, ...], *, remove: bool, as_json: bool) -> None:
    stored = _stored_value(os.environ)
    names = parse_names(raw_arguments, stored=stored, allow_stored=remove)
    warnings = ownership_warnings(names) if not remove else []
    value = apply_changes(stored, names, remove=remove)
    if IS_WINDOWS:
        write_user_environment_value(value)
        target = "windows-user-environment"
    else:
        target = "shell-profile"
    process_value = os.environ.get(FEATURES_ENV_VAR)
    if IS_WINDOWS and process_value is not None and process_value != value:
        warnings.append(
            "This shell's OMNIGENT_FEATURES differs and keeps overriding it; "
            "open a new terminal before restarting the host."
        )
    if as_json:
        payload: dict[str, Any] = {
            "env_var": FEATURES_ENV_VAR,
            "value": value,
            "target": target,
            "written": IS_WINDOWS,
            "warnings": warnings,
            "restart_required": True,
            "restart_commands": list(_RESTART_COMMANDS),
        }
        if not IS_WINDOWS:
            payload["shell_line"] = _export_line(value)
        click.echo(json.dumps(payload, indent=2))
        return
    for warning in warnings:
        click.echo(f"warning: {warning}", err=True)
    if IS_WINDOWS:
        shown = value or "(unset)"
        click.echo(f"Set the user environment variable {FEATURES_ENV_VAR} to: {shown}")
    else:
        click.echo(
            f"Add this line to your shell profile (nothing was edited):\n  {_export_line(value)}"
        )
    click.echo(
        "Restart the host to apply it: "
        + ", then ".join(f"`{command}`" for command in _RESTART_COMMANDS)
        + " (run from a new terminal)."
    )


@click.group("features", invoke_without_command=True)
@click.option("--json", "as_json", is_flag=True, help="Print the flags as JSON.")
@click.pass_context
def features_command(context: click.Context, as_json: bool) -> None:
    """List the release flags this version knows, and set runner flags for this host."""
    if context.invoked_subcommand is not None:
        return
    process_value = os.environ.get(FEATURES_ENV_VAR)
    user_value = read_user_environment_value()
    host = find_running_host()
    rows = build_rows(process_value, user_value, host_value=None if host is None else host.value)
    if host is None or host.value is None:
        # No host, or one whose environment is unreadable: nothing is known to run.
        rows = [dataclasses.replace(row, effective=None) for row in rows]
    invalid = unknown_names(effective_value(process_value, user_value))
    saved = user_value if IS_WINDOWS else process_value
    mismatch = host_mismatch_warning(host, saved)
    if as_json:
        click.echo(
            json.dumps(
                {
                    "env_var": FEATURES_ENV_VAR,
                    "process_value": process_value,
                    "user_value": user_value,
                    "host_running": host is not None,
                    "host_pid": None if host is None else host.pid,
                    "host_value": None if host is None else host.value,
                    "unknown_names": invalid,
                    "warnings": [mismatch] if mismatch else [],
                    "flags": [row.as_dict() for row in rows],
                },
                indent=2,
            )
        )
        return
    click.echo(format_table(rows))
    if host is None:
        click.echo("no host running")
    elif host.value is None:
        click.echo(f"host pid {host.pid} is running; its environment could not be read")
    if mismatch:
        click.echo(f"warning: {mismatch}", err=True)
    if invalid:
        click.echo(
            f"warning: {FEATURES_ENV_VAR} names unknown flag(s) ({', '.join(invalid)}); "
            "the host fails at startup until they are removed (`omni features unset`).",
            err=True,
        )


@features_command.command("set", context_settings=_DISABLE_NAMES)
@click.argument("names", nargs=-1, required=True)
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
def features_set(names: tuple[str, ...], as_json: bool) -> None:
    """Enable flags for this host's runners; prefix a name with - to disable it."""
    _edit(names, remove=False, as_json=as_json)


@features_command.command("unset", context_settings=_DISABLE_NAMES)
@click.argument("names", nargs=-1, required=True)
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
def features_unset(names: tuple[str, ...], as_json: bool) -> None:
    """Remove flags (enable or disable entries) so they use their defaults again."""
    _edit(names, remove=True, as_json=as_json)


def register_command(cli_group: Any) -> click.Command:
    """Add ``features`` to the root click group and return it."""
    cli_group.add_command(features_command)
    return features_command
