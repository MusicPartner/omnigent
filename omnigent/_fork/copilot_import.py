"""Import GitHub Copilot's own chats, and go on with them in the terminal.

Copilot records each chat in ``session-state/<id>/events.jsonl`` under its home folder. The
server gives an imported chat a session id made from the id of its source, and nobody can choose
or change a session id. So that id proves which recording a session may open; its labels, which
everyone who may edit the session can write, do not.

A chat that a terminal went on to, as with ``/new``, has a session id of its own. There the
runner that ran the terminal notes the recording on this computer, and only the first session
that starts on it, as the one that continues the terminal's session, may ever open it. On another
computer there is no recording to take: Copilot begins one there, and is told the chat as text.
"""

from __future__ import annotations

import contextlib
import functools
import itertools
import json
import logging
import time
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
# What ``AcpExecutor`` calls itself, and the SDK session its provider.
_OUR_NAME = "omnigent"
_MODELS = "omnigent.session_import.models"
_LOCAL = "omnigent.session_import.local"
# What the instructions of older chats say, as they were written then: chats since the first
# import have a mark. Every chat has the first text since 2026-11; the others came with tools.
_OUR_INSTRUCTIONS = (
    "embed it in your reply as `![description](/absolute/workspace/path/image.png)`",
    "the Omnigent runtime posts the message",
    "Omnigent app's embedded browser pane",
)
# A recording starts with one record about the chat; a longer first line is no such record.
_START_BYTES = 1024 * 1024
# A new chat gets its recording with its first message, so its mark may stand alone at first.
_NEW_CHAT_S = 24 * 60 * 60
_logger = logging.getLogger(__name__)


def is_import_of(session_id: str, copilot_id: str | None) -> bool:
    """Whether the server made *session_id* by importing the Copilot chat *copilot_id*."""
    if copilot_id is None or recording_uuid(copilot_id) is None:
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
    return next(
        (
            name
            for name in _recorded_ids()
            if is_import_of(session_id, name) or claimed_by(name) == session_id
        ),
        own,
    )


def recording_uuid(name: str) -> uuid.UUID | None:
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


def _released_folder() -> Path:
    from omnigent.native.native_bridge_common import native_bridge_data_dir

    return native_bridge_data_dir() / "copilot-released"


def claimed_by(copilot_id: str) -> str | None:
    """The session that a recording belongs to; ``None`` while it is free."""
    return _noted(f"{copilot_id}.claim")


def _noted(name: str) -> str | None:
    try:
        return (_released_folder() / name).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def belongs_to_a_chat(copilot_id: str) -> bool:
    """Whether an Omnigent chat has this recording: it claimed it, or the id was made for it."""
    parsed = recording_uuid(copilot_id)
    return parsed is not None and (parsed.version == 5 or claimed_by(copilot_id) is not None)


def release_recording(copilot_id: str, session_id: str) -> bool:
    """Let one session that continues *session_id* open what its terminal wrote.

    ``False`` for a recording that another session has already.
    """
    if recording_uuid(copilot_id) is None or belongs_to_a_chat(copilot_id):
        return False
    folder = _released_folder()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / copilot_id).write_text(session_id, encoding="utf-8")
    return True


def claim_recording(session_id: str, copilot_id: str | None, continues: str | None) -> bool:
    """Whether *session_id* may open an imported or released recording; the first one keeps it.

    :param continues: The session that *session_id* was made from.
    """
    parsed = recording_uuid(copilot_id) if copilot_id is not None else None
    if copilot_id is None or parsed is None:
        return False
    if (owner := claimed_by(copilot_id)) is not None:
        return owner == session_id
    from omnigent.harnesses.copilot_native import bridge, forwarder

    folder = _released_folder()
    imported = is_import_of(session_id, copilot_id)
    if not imported:
        # The id of a chat's own terminal stays free for that chat, which may not have run here.
        if not continues or parsed.version == 5:
            return False
        left_by = _noted(copilot_id)
        if left_by == continues:
            # The chat has nothing of the recording yet. A position behind a record that it does
            # not hold makes the mirror post all of it, also when the runner restarts before that.
            forwarder._write_state(
                bridge.bridge_dir_for_session_id(session_id),
                forwarder._ForwardState(seen_uuids=[copilot_id]),
            )
        # Without a note or a recording the chat went on on another computer.
        elif left_by is not None or bridge.copilot_session_recording_exists(copilot_id):
            return False
    folder.mkdir(parents=True, exist_ok=True)
    try:
        with (folder / f"{copilot_id}.claim").open("x", encoding="utf-8") as claim:
            claim.write(session_id)
    except FileExistsError:
        return False
    if not imported:  # an imported chat that was deleted can be imported again
        note_opened(copilot_id)
    return True


def _opened_folder() -> Path:
    from omnigent.native.native_bridge_common import native_bridge_data_dir

    return native_bridge_data_dir() / "copilot-opened"


def note_opened(session_id: str) -> None:
    """Remember a chat that Omnigent opened without a terminal: it is on the page already."""
    if recording_uuid(session_id) is None:
        return
    folder = _opened_folder()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / session_id).touch()
    except OSError:
        _logger.warning("The import will offer Copilot chat %s", session_id, exc_info=True)
        return
    _forget_gone(folder)


def _forget_gone(folder: Path) -> None:
    """Remove the old marks in *folder* whose chat has no recording any more."""
    from omnigent.harnesses.copilot_native import bridge

    with contextlib.suppress(OSError):
        # Without the folder of all recordings nothing says that one of them is gone.
        if not (bridge.copilot_home() / "session-state").is_dir():
            return
        for mark in list(folder.iterdir()):
            with contextlib.suppress(OSError):
                if (
                    recording_uuid(mark.name) is not None
                    and time.time() - mark.stat().st_mtime > _NEW_CHAT_S
                    and not bridge.copilot_events_file(mark.name).exists()
                ):
                    mark.unlink(missing_ok=True)


def _person_started(name: str) -> bool:
    """Whether it can be the person's own chat: Omnigent's terminals have an id of version 5."""
    parsed = recording_uuid(name)
    return parsed is not None and parsed.version != 5 and not (_opened_folder() / name).exists()


def _started_by_a_program(recording: Path) -> bool:
    """Whether Copilot itself started this chat, out of another one, or Omnigent did.

    Omnigent gives Copilot its name over ACP, and names the provider of a connection in the SDK.
    An SDK chat on the person's own sign-in has only the instructions from Omnigent.
    """
    if _about(recording).get("client_name") == _OUR_NAME:
        return True
    try:
        with recording.open("rb") as records:
            start, *lines = records.read(_START_BYTES).split(b"\n")
    except OSError:
        return False
    data = _record_data(start)
    return (
        bool(data.get("detachedFromSpawningParentSessionId"))
        or str(data.get("selectedModel")).startswith(f"{_OUR_NAME}/")
        or any(
            text in str(_record_data(line).get("content"))
            for line in lines
            if b'"system.message"' in line
            for text in _OUR_INSTRUCTIONS
        )
    )


def _record_data(line: bytes) -> dict[str, Any]:
    try:
        record = json.loads(line)
    except ValueError:
        return {}
    data = record.get("data") if isinstance(record, dict) else None
    return data if isinstance(data, dict) else {}


def _hidden(record: dict[str, Any]) -> bool:
    """Whether Copilot wrote this message in the person's name, such as a skill's text."""
    data = record.get("data")
    return (
        record["type"] == "user.message"
        and isinstance(data, dict)
        and bool(data.get("source") or data.get("isAutopilotContinuation"))
    )


def _about(recording: Path) -> dict[str, Any]:
    from omnigent._fork.copilot_native_hook_watch import read_workspace

    return read_workspace(recording.parent / "workspace.yaml")


def _details(recording: Path) -> tuple[str | None, str | None]:
    """The folder and the title that Copilot keeps beside *recording*."""
    stored = _about(recording)
    folder, title = (
        value.strip() or None if isinstance(value, str) else None
        for value in (stored.get("cwd"), stored.get("name"))
    )
    return folder, title


def load_copilot_session(module: Any, session_id: str) -> LocalSessionImport:
    """Load one chat from Copilot's recording, as the terminal's mirror reads it."""
    from omnigent.harnesses.copilot_native import bridge, forwarder

    recording = bridge.copilot_events_file(session_id) if recording_uuid(session_id) else None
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
        item = None if _hidden(record) else forwarder._event_to_item(record, _AGENT)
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
        newest = module._recent_unique_sessions_with_recency(chats, limit=len(chats))
        # Only as many recordings are opened as the list needs.
        own = (
            chat
            for chat in newest
            if not _started_by_a_program(bridge.copilot_events_file(chat[0]))
        )
        return list(itertools.islice(own, limit))

    return recent


def _load(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    @functools.wraps(original)
    def load(source: str, session_id: str, *, full_history: bool = False) -> LocalSessionImport:
        if source != SOURCE:
            return original(source, session_id, full_history=full_history)
        return load_copilot_session(module, session_id)

    return load


def _command_choice(original: Any, module: Any) -> Any:
    """Offer Copilot too; reading ``ImportSource`` here would load the terminal code at start."""
    harness = next(param for param in original.params if param.name == "harness")
    everything, *sources = harness.type.choices
    harness.type = module.click.Choice(
        [everything, *sorted([*sources, SOURCE])], case_sensitive=False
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
