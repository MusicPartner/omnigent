"""Add, change and delete the host's ACP agents for the Settings form.

The writer works on the rows of ``acp.agents`` as they are in ``config.yaml``, so settings the
form does not know and rows it cannot read stay. ``omni setup`` takes the same lock
(``omnigent/_fork/acp_config_lock.py``).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import yaml
from filelock import FileLock, Timeout

from omnigent._fork.acp_identity import shown_by_row
from omnigent._platform import IS_WINDOWS
from omnigent.acp_builtin_agents import COPILOT_CLI, MAX_ACP_SLUG_LENGTH
from omnigent.config import global_config_path, load_global_config, save_global_config
from omnigent.native.shell import split_command
from omnigent.onboarding.acp_auth import slugify

# How long a save from the web waits while ``omni setup`` holds the list.
_LOCK_TIMEOUT_S = 5.0
# A name only, so a pasted key is refused instead of being stored in plain text.
_VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class AcpAgentRefused(ValueError):
    """A change that is not made; the message says what to do instead."""


@dataclass(frozen=True)
class AcpAgentForm:
    """What the form edits. ``name`` is read only when an agent is added."""

    name: str
    command: str
    model: str | None = None
    env_passthrough: tuple[str, ...] = ()


@contextmanager
def acp_config_lock(timeout: float = -1) -> Iterator[None]:
    """Hold the host's ACP agent list; a negative *timeout* waits."""
    path = global_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(f"{path}.acp.lock", timeout=timeout):
        yield


def _read(path: Path) -> tuple[dict[str, object], list[object]]:
    """Return the ``acp:`` block and its rows, or refuse a shape that a save would replace."""
    try:
        block = load_global_config(path).get("acp") or {}
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise AcpAgentRefused(
            "config.yaml on this host can't be read. Fix it, then try again."
        ) from exc
    rows = (block.get("agents") or []) if isinstance(block, dict) else None
    if not isinstance(block, dict) or not isinstance(rows, list):
        raise AcpAgentRefused(
            "The acp: part of config.yaml on this host is not a list of agents. Fix it there."
        )
    return block, rows


def _ids(rows: list[object]) -> list[str | None]:
    """The id each row is shown under, ``None`` where it is not shown."""
    try:
        shown = shown_by_row(rows)
    except ValueError as exc:
        raise AcpAgentRefused(
            f"An agent in config.yaml on this host can't be read: {exc}. Fix it there."
        ) from exc
    return [shown[index].slug if index in shown else None for index in range(len(rows))]


def listed_acp_agents() -> list[dict[str, object]]:
    """The host's ACP agents as the form shows them; the built-in Copilot is not editable."""
    _, rows = _read(global_config_path())
    _ids(rows)
    return [
        {
            "id": entry.slug,
            "name": entry.name,
            "command": entry.command,
            "model": entry.model,
            "env_passthrough": list(entry.env_passthrough),
            "editable": entry.slug != COPILOT_CLI.slug,
        }
        for entry in shown_by_row(rows).values()
    ]


def _fields(form: AcpAgentForm) -> dict[str, object]:
    """Return the row's values for *form*; an empty one is ``None``."""
    command = form.command.strip()
    try:
        parts = split_command(command, windows=IS_WINDOWS)
    except ValueError:
        parts = []
    if not parts:
        raise AcpAgentRefused("Enter the command that starts the agent, with its quotes closed.")
    names = list(dict.fromkeys(name.strip() for name in form.env_passthrough if name.strip()))
    if not all(_VARIABLE_NAME.fullmatch(name) for name in names):
        raise AcpAgentRefused("Enter variable names such as XAI_API_KEY, never their values.")
    model = (form.model or "").strip()
    return {"command": command, "model": model or None, "env_passthrough": names or None}


def _row(old: dict[str, object], fields: dict[str, object]) -> dict[str, object]:
    merged = {**old, **fields}
    return {key: value for key, value in merged.items() if key not in fields or value is not None}


def _row_of(ids: list[str | None], agent_id: str) -> int:
    if agent_id == COPILOT_CLI.slug:
        raise AcpAgentRefused("GitHub Copilot is changed on its own card in Settings > Harnesses.")
    if agent_id not in ids:
        raise AcpAgentRefused("That agent is no longer in config.yaml. Reload the page.")
    return ids.index(agent_id)


def _added(rows: list[object], form: AcpAgentForm) -> list[object]:
    name = form.name.strip()
    if not name or "\n" in name:
        raise AcpAgentRefused("Enter a name for the agent.")
    if len(slugify(name)) > MAX_ACP_SLUG_LENGTH:
        raise AcpAgentRefused(f"Use a shorter name, at most {MAX_ACP_SLUG_LENGTH} characters.")
    used = {
        slugify(str(row["name"]))
        for row, shown in zip(rows, _ids(rows), strict=True)
        if isinstance(row, dict) and shown
    }
    if slugify(name) in used:
        raise AcpAgentRefused(f"An agent named {name} is already on this host.")
    changed = [*rows, _row({"name": name}, _fields(form))]
    ids = _ids(changed)
    if ids[:-1] != _ids(rows) or ids[-1] in (None, COPILOT_CLI.slug):
        raise AcpAgentRefused("GitHub Copilot has its own card in Settings > Harnesses.")
    return changed


def _changed(rows: list[object], agent_id: str, form: AcpAgentForm) -> list[object]:
    before = _ids(rows)
    index = _row_of(before, agent_id)
    old = rows[index]
    assert isinstance(old, dict)
    changed = [*rows[:index], _row(old, _fields(form)), *rows[index + 1 :]]
    if _ids(changed) != before:
        raise AcpAgentRefused(
            "With that command the agent would get another id, and its sessions would lose it. "
            "Add it as a new agent instead."
        )
    return changed


def _without(rows: list[object], agent_id: str) -> list[object]:
    before = _ids(rows)
    index = _row_of(before, agent_id)
    changed = [*rows[:index], *rows[index + 1 :]]
    if _ids(changed) != [*before[:index], *before[index + 1 :]]:
        raise AcpAgentRefused(
            "Another agent has the same name and would take this one's id. "
            "Delete that one first, or rename one in config.yaml."
        )
    return changed


def _write(change: Callable[[list[object]], list[object]]) -> list[dict[str, object]]:
    """Save what *change* makes of the rows, and return the new list."""
    try:
        with acp_config_lock(_LOCK_TIMEOUT_S):
            path = global_config_path()
            block, rows = _read(path)
            save_global_config({"acp": {**block, "agents": change(rows)}}, path=path)
    except Timeout as exc:
        raise AcpAgentRefused(
            "`omni setup` on this host is changing the agents. Finish there, then try again."
        ) from exc
    return listed_acp_agents()


def save_acp_agent(agent_id: str | None, form: AcpAgentForm) -> list[dict[str, object]]:
    """Add the agent (no *agent_id*) or change it, and return the list.

    :raises AcpAgentRefused: When the change is not made.
    """
    if agent_id is None:
        return _write(lambda rows: _added(rows, form))
    return _write(lambda rows: _changed(rows, agent_id, form))


def delete_acp_agent(agent_id: str) -> list[dict[str, object]]:
    """Delete the agent and return the list.

    :raises AcpAgentRefused: When the change is not made.
    """
    return _write(lambda rows: _without(rows, agent_id))
