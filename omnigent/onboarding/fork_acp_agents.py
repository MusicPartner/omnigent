"""Add, change and delete the host's ACP agents for the Settings form.

The writer works on the rows of ``acp.agents`` as they are in ``config.yaml``, so settings the
form does not know and rows it cannot read stay. ``omni setup`` takes the same lock
(``omnigent/_fork/acp_config_lock.py``).
"""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import yaml
from filelock import FileLock, Timeout

from omnigent._fork.acp_identity import shown_by_row
from omnigent._platform import IS_WINDOWS
from omnigent.acp_builtin_agents import BUILTIN_ACP_AGENTS, COPILOT_CLI, MAX_ACP_SLUG_LENGTH
from omnigent.config import global_config_path, load_global_config, save_global_config
from omnigent.native.shell import split_command
from omnigent.onboarding.acp_auth import slugify

# How long a save from the web waits while ``omni setup`` holds the list.
_LOCK_TIMEOUT_S = 5.0
# A name only, so a pasted key is refused instead of being stored in plain text.
_VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_HELD = (
    "config.yaml on this host can't be opened; another program may have it. "
    "Close it, then try again."
)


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
        config: object = load_global_config(path)
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise AcpAgentRefused(
            "config.yaml on this host can't be read. Fix it, then try again."
        ) from exc
    except OSError as exc:
        raise AcpAgentRefused(_HELD) from exc
    if not isinstance(config, dict):
        raise AcpAgentRefused("config.yaml on this host does not hold settings. Fix it there.")
    block = config.get("acp") or {}
    rows = (block.get("agents") or []) if isinstance(block, dict) else None
    if not isinstance(block, dict) or not isinstance(rows, list):
        raise AcpAgentRefused(
            "The acp: part of config.yaml on this host is not a list of agents. Fix it there."
        )
    return block, rows


def _readable(row: object) -> bool:
    try:
        shown_by_row([row])
    except ValueError:
        return False
    return True


def _unreadable(rows: list[object]) -> str:
    """Name the entry and setting that can't be read, without the value: it may be a key."""
    for row in rows:
        if not isinstance(row, dict) or _readable(row):
            continue
        wrong = [
            str(key)
            for key in row
            if key not in ("name", "command")
            and _readable({other: value for other, value in row.items() if other != key})
        ]
        setting = f"its {wrong[0]} setting" if wrong else "its settings"
        return f'The agent "{row.get("name")}" in config.yaml on this host: fix {setting} there.'
    return "An agent in config.yaml on this host can't be read. Fix it there."


def _ids(rows: list[object]) -> list[str | None]:
    """The id each row is shown under, ``None`` where it is not shown."""
    try:
        shown = shown_by_row(rows)
    except ValueError:
        # The cause holds the value, so it is not chained into a log.
        raise AcpAgentRefused(_unreadable(rows)) from None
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


def _unquoted_path(command: str, program: str) -> str | None:
    """Return the program's path when a space in it cut *command* short."""
    if command.startswith(('"', "'")) or shutil.which(program):
        return None
    words = command.split(" ")
    joined = (" ".join(words[:count]) for count in range(2, len(words) + 1))
    return next((path for path in joined if shutil.which(path)), None)


def _fields(form: AcpAgentForm) -> dict[str, object]:
    """Return the row's values for *form*; an empty one is ``None``."""
    command = form.command.strip()
    try:
        parts = split_command(command, windows=IS_WINDOWS)
    except ValueError:
        parts = []
    if not parts or "\0" in command:
        raise AcpAgentRefused("Enter the command that starts the agent, with its quotes closed.")
    if path := _unquoted_path(command, parts[0]):
        raise AcpAgentRefused(f'Put the path in quotes: "{path}"')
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
    slug = slugify(name)
    if len(slug) > MAX_ACP_SLUG_LENGTH:
        raise AcpAgentRefused(f"Use a shorter name, at most {MAX_ACP_SLUG_LENGTH} characters.")
    if any(slug == agent.slug for agent in BUILTIN_ACP_AGENTS):
        raise AcpAgentRefused(f"{name} is the name of a built-in agent. Use another name.")
    before = _ids(rows)
    used = {
        slugify(str(row["name"]))
        for row, shown in zip(rows, before, strict=True)
        if isinstance(row, dict) and shown
    }
    if slug in used:
        raise AcpAgentRefused(f"An agent named {name} is already on this host.")
    if slug in before:
        raise AcpAgentRefused(
            f'Another agent on this host already has the id "{slug}". Use another name.'
        )
    changed = [*rows, _row({"name": name}, _fields(form))]
    ids = _ids(changed)
    if ids[-1] in (None, COPILOT_CLI.slug):
        raise AcpAgentRefused("GitHub Copilot has its own card in Settings > Harnesses.")
    if ids[:-1] != before:
        raise AcpAgentRefused("With that name another agent would lose its id. Use another name.")
    return changed


def _changed(rows: list[object], agent_id: str, form: AcpAgentForm) -> list[object]:
    before = _ids(rows)
    index = _row_of(before, agent_id)
    old = rows[index]
    assert isinstance(old, dict)
    fields = _fields(form)
    # A model that is not text is not in the form, so an empty field leaves it.
    if fields["model"] is None and not isinstance(old.get("model"), str):
        del fields["model"]
    changed = [*rows[:index], _row(old, fields), *rows[index + 1 :]]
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
    except OSError as exc:
        raise AcpAgentRefused(_HELD) from exc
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
