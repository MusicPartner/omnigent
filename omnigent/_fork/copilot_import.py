"""Import GitHub Copilot's own chats, and go on with them in the terminal.

Copilot records each chat in ``session-state/<id>/events.jsonl`` under its home folder. The
server gives an imported chat a session id made from the id of its source, and nobody can choose
or change a session id. So that id proves which recording a session may open; its labels, which
everyone who may edit the session can write, do not.
"""

from __future__ import annotations

import functools
import uuid
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast, get_args

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.session_import.models import LocalSessionImport

SOURCE = "copilot"
_LABEL = "GitHub Copilot"
_AGENT = "copilot-native-ui"
_MODELS = "omnigent.session_import.models"
_LOCAL = "omnigent.session_import.local"


def is_import_of(session_id: str, copilot_id: str | None) -> bool:
    """Whether the server made *session_id* by importing the Copilot chat *copilot_id*."""
    if copilot_id is None or _uuid(copilot_id) is None:
        return False
    # ``_import_conversation_id`` of ``omnigent/server/routes/imports.py``.
    made = sha256(f"import:{SOURCE}:{copilot_id}".encode()).hexdigest()[:32]
    return session_id == made


def recorded_id(session_id: str) -> str:
    """The id under which Copilot records *session_id* on this computer."""
    from omnigent.harnesses.copilot_native import bridge

    own = bridge.copilot_session_id_for_conversation(session_id)
    if bridge.copilot_session_recording_exists(own):
        return own
    return next((name for name in _recorded_ids() if is_import_of(session_id, name)), own)


def _uuid(name: str) -> uuid.UUID | None:
    """The id that *name* spells in Copilot's own way; it never holds a path."""
    try:
        parsed = uuid.UUID(name)
    except ValueError:
        return None
    return parsed if str(parsed) == name else None


def _recorded_ids() -> list[str]:
    from omnigent.harnesses.copilot_native import bridge

    try:
        return [entry.name for entry in (bridge.copilot_home() / "session-state").iterdir()]
    except FileNotFoundError:
        return []


def _person_started(name: str) -> bool:
    """Whether it can be the person's own chat: Omnigent's terminals have an id of version 5."""
    parsed = _uuid(name)
    return parsed is not None and parsed.version != 5


def _details(recording: Path) -> tuple[str | None, str | None]:
    """The folder and the title that Copilot keeps beside *recording*."""
    import yaml

    from omnigent.util import yaml_load

    try:
        text = (recording.parent / "workspace.yaml").read_text(encoding="utf-8")
        stored = yaml_load.load(text)
    except (OSError, ValueError, yaml.YAMLError):
        return None, None
    if not isinstance(stored, dict):
        return None, None
    folder, title = (
        value.strip() or None if isinstance(value, str) else None
        for value in (stored.get("cwd"), stored.get("name"))
    )
    return folder, title


def load_copilot_session(module: Any, session_id: str) -> LocalSessionImport:
    """Load one chat from Copilot's recording, as the terminal's mirror reads it."""
    from omnigent.harnesses.copilot_native import bridge, forwarder

    recording = bridge.copilot_events_file(session_id) if _uuid(session_id) else None
    if recording is None or not recording.is_file():
        raise module.SessionImportNotFoundError(f"{_LABEL} session {session_id!r} was not found")
    read = module.TranscriptRead()
    # Past the budget only the recording's end is read, and what came before is left out.
    byte_offset, byte_limit = module._tail_window(recording)
    read.earlier_history_omitted = bool(byte_offset)
    folder, title = _details(recording)
    items = []
    for _, record in module._transcript_records(
        recording, read, byte_offset=byte_offset, byte_limit=byte_limit
    ):
        if not isinstance(record.get("type"), str):
            read.undecodable += 1
            continue
        if folder is None and record["type"] == "session.start":
            data = record.get("data")
            context = data.get("context") if isinstance(data, dict) else None
            cwd = context.get("cwd") if isinstance(context, dict) else None
            folder = cwd.strip() or None if isinstance(cwd, str) else None
        item = forwarder._event_to_item(record, _AGENT)
        if item is not None:
            items.append(
                module.NewConversationItem(
                    type=item.item_type,
                    response_id=module._bounded_response_id(item.response_id),
                    data=module.parse_item_data(item.item_type, item.item_data),
                )
            )
    if not items:
        module.raise_without_history(SOURCE, session_id, read)
    return module.LocalSessionImport(
        source=SOURCE,
        external_session_id=session_id,
        workspace=folder,
        items=tuple(items),
        native_title=title,
        earlier_history_omitted=read.earlier_history_omitted,
    )


def _list(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    @functools.wraps(original)
    def recent(source: str, *, limit: int) -> list[tuple[str, float]]:
        if source != SOURCE:
            return original(source, limit=limit)
        from omnigent.harnesses.copilot_native import bridge

        # A chat without a message has no recording yet.
        chats = [
            (recording, name)
            for name in _recorded_ids()
            if _person_started(name) and (recording := bridge.copilot_events_file(name)).is_file()
        ]
        return module._recent_unique_sessions_with_recency(chats, limit=limit)

    return recent


def _load(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    @functools.wraps(original)
    def load(source: str, session_id: str, *, full_history: bool = False) -> LocalSessionImport:
        if source != SOURCE:
            return original(source, session_id, full_history=full_history)
        return load_copilot_session(module, session_id)

    return load


def _command_choice(original: Any, module: Any) -> Any:
    """Offer what can be imported, instead of a second list of it."""
    from omnigent.session_import.models import ImportSource

    harness = next(param for param in original.params if param.name == "harness")
    harness.type = module.click.Choice(
        ["all", *sorted(get_args(ImportSource))], case_sensitive=False
    )
    return original


for _patch in (
    Patch(
        _MODELS,
        "ImportSource",
        lambda original, _module: cast(Any, Literal)[(*get_args(original), SOURCE)],
        None,
        "GitHub Copilot is a source of chats to import",
    ),
    Patch(
        _MODELS,
        "IMPORT_SOURCE_LABELS",
        lambda original, _module: {**original, SOURCE: _LABEL},
        None,
        "name GitHub Copilot in the messages of an import",
    ),
    Patch(
        _LOCAL,
        "_recent_local_sessions_with_recency",
        _list,
        "dca4136de9475963",
        "list the chats that the person had with Copilot",
    ),
    Patch(
        _LOCAL,
        "_load_uncapped_local_session",
        _load,
        "bd5aa9f4bc14665a",
        "read a chat from Copilot's recording",
    ),
    Patch(
        "omnigent.cli",
        "import_session_command",
        _command_choice,
        None,
        "`omni import --harness copilot`",
    ),
):
    register(_patch)
