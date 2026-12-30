"""The modes a person chose for native Copilot: set at the launch, read back, and kept.

Copilot has no option for each mode, so ``/permissions`` is its first input, on a resumed session
too, and its answer on the screen confirms both modes. A person can still change them in the
terminal, so the relay leaves a decision to Copilot only while the mode Copilot recorded is no
looser than the chosen one. Everything else becomes a card.
"""

from __future__ import annotations

import dataclasses
import json
import re
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.copilot_modes import (
    EXECUTION,
    EXECUTION_MODES,
    LABEL,
    MODE,
    PERMISSION_MODES,
)
from omnigent._fork.copilot_native_launch import HARNESS, _not_supported

if TYPE_CHECKING:
    from omnigent.inner.datamodel import TerminalEnvSpec

# They would answer Copilot's questions or choose another mode.
_OTHER_MODE = ("--allow-", "--yolo", "--autopilot", "--plan", "--mode=")
# They would take the place of its first input.
_OTHER_INPUT = ("-i", "--interactive", "-p", "--prompt")
_CONFIRM_S = 90.0
_POLL_S = 0.3
# The first records are written while the first message is already on its way.
_RECORD_S = 2.0
# An update can change Copilot's questions. A key goes only to the text it was proved on, with
# Copilot 1.0.129; any other text gets none, and the start ends with a note.
# Copilot asks this only with manual approval; the first row would allow everything.
_AUTOPILOT_TITLE = "Enableautopilotmode"
_AUTOPILOT_ROWS = (
    "❯1.UseAllowAllforthissession2.UseAssistedPermissionsforthissession"
    "3.UseManualApprovalforthissession4.Cancel(Esc)"
)
_KEEP_MANUAL = "3"
_SHOWN_PERMISSION = {
    "manual": "Manual Approval",
    "assisted": "Assisted Permissions",
    "allow-all": "Allow All",
}
_SHOWN_EXECUTION = {"agent": "interactive", "plan": "plan", "autopilot": "autopilot"}
_STATUS_MODES = re.compile(
    rf"(Interactive|Plan|Autopilot)(?: \(limited\))? · ({'|'.join(_SHOWN_PERMISSION.values())})"
)
_RECORDED_PERMISSION = {"off": "manual", "auto": "assisted", "on": "allow-all"}


@dataclasses.dataclass(frozen=True)
class Modes:
    """What a person chose for one session."""

    permission: str = PERMISSION_MODES[0]
    execution: str = EXECUTION_MODES[0]


def chosen_modes(labels: Mapping[str, str]) -> Modes | None:
    """Return the modes of a session the server enrolled for this harness, else ``None``."""
    permission, execution = labels.get(MODE), labels.get(EXECUTION)
    if labels.get(LABEL) != HARNESS or permission not in PERMISSION_MODES:
        return None
    return Modes(permission, execution if execution in EXECUTION_MODES else EXECUTION_MODES[0])


def with_modes(spec: TerminalEnvSpec, modes: Modes, version: str) -> TerminalEnvSpec:
    """Return *spec* so that Copilot starts in *modes*; raise when it cannot.

    A Copilot without these modes still starts for manual review: the relay asks for each call.
    """
    from packaging.version import Version

    from omnigent.inner.copilot_cli_modes import _MIN_VERSION
    from omnigent.onboarding.fork_harness_state import COPILOT_CLI_KEY, update_step

    # The "=" tells "--mode" from "--model".
    conflicts = (arg for arg in spec.args if f"{arg}=".startswith(_OTHER_MODE + _OTHER_INPUT))
    if conflict := next(conflicts, None):
        raise _not_supported(
            f"GitHub Copilot's argument {conflict} cannot be combined with the permission mode "
            "chosen for this session. Remove it, then start the session again."
        )
    assert spec.command
    if Version(version.partition("-")[0]).release < _MIN_VERSION:
        if modes == Modes():
            return spec
        needed = ".".join(map(str, _MIN_VERSION))
        raise _not_supported(
            f"GitHub Copilot {version} does not know the permission mode {modes.permission} with "
            f"the execution mode {modes.execution}; {needed} or newer is needed. "
            f"{update_step(COPILOT_CLI_KEY, spec.command)}, then start the session again."
        )
    start = "plan" if modes.execution == "plan" else "interactive"
    first_input = f"/permissions {modes.permission}"
    return dataclasses.replace(spec, args=[*spec.args, "--mode", start, "-i", first_input])


def _shown_modes(pane: str) -> tuple[str, str]:
    """Return the permission policy and execution mode that Copilot reported last on *pane*."""
    # Its answer wraps at any word, beside the border of the sidebar.
    text = re.sub(r"[^a-z]+", " ", pane.lower())
    policies = "|".join(_SHOWN_PERMISSION.values()).lower()
    permission = re.findall(rf"permission policy ({policies}) for this session", text)
    execution = re.findall(r"execution mode (interactive|plan|autopilot)", text)
    return (permission or [""])[-1], (execution or [""])[-1]


def _asks_for_autopilot(pane: str) -> bool:
    """Whether Copilot asks exactly what our key was proved on; a chat can only quote it."""
    from omnigent._fork.copilot_native_pane import _QUESTION_HINT, _question_open
    from omnigent.harnesses.copilot_native import bridge

    if not _question_open(pane, bridge):
        return False
    # The last box above the last hint: a person's own status line can stand under it.
    *_, hint = _QUESTION_HINT.finditer(pane)
    box = pane[: hint.start()].rpartition("╭")[2]
    question = re.sub(r"[\s│┃─╮]+", "", box)
    return question.startswith(_AUTOPILOT_TITLE) and _AUTOPILOT_ROWS in question


def confirm_modes(socket_path: str, tmux_target: str, modes: Modes) -> None:
    """Wait until Copilot shows *modes* on its screen; raise when it does not.

    Autopilot follows here and not as an option: below allow-all Copilot asks which permissions
    to use, and as an option that question would hold the first message.
    """
    from omnigent._fork.copilot_native_pane import (
        _QUESTION_HINT,
        _asks_for_trust,
        _composer,
        _marks_yes,
    )
    from omnigent.harnesses.copilot_native import bridge

    def keys(*names: str) -> None:
        bridge._run_tmux(socket_path, "send-keys", "-t", tmux_target, *names)

    wanted = (_SHOWN_PERMISSION[modes.permission].lower(), _SHOWN_EXECUTION[modes.execution])
    to_autopilot = "/autopilot on"
    trusted = typed = entered = answered = False
    asks = False
    composer = None
    deadline = time.monotonic() + _CONFIRM_S
    while time.monotonic() < deadline and bridge._session_alive(socket_path, tmux_target):
        pane = bridge._capture_pane(socket_path, tmux_target)
        composer = _composer(pane)
        # The trust question comes before the first input box; a later one can quote it.
        trusted = trusted or composer is not None
        shown = _shown_modes(pane)
        if composer and shown[1] and (status := _STATUS_MODES.search(composer.status)):
            # A low screen cuts the answer off, and a resumed chat can quote another one.
            shown = (status[2].lower(), status[1].lower())
        if shown == wanted:
            return
        # A question without a key of ours is the person's, who can answer it until the end.
        asks = not composer and _QUESTION_HINT.search(pane) is not None
        if not trusted and _asks_for_trust(pane, bridge) and _marks_yes(pane):
            keys("Enter")
            trusted = True
        elif modes.execution == "autopilot" and shown == (wanted[0], "interactive"):
            if not typed and composer and composer.text == "":
                keys("-l", to_autopilot)
                typed = True
            elif not entered and composer and composer.text == to_autopilot:
                keys("Enter")
                entered = True
            elif entered and not answered and _asks_for_autopilot(pane):
                keys(_KEEP_MANUAL)
                answered = True
        time.sleep(_POLL_S)
    if asks:
        raise _not_supported(
            "GitHub Copilot asks something at its start that Omnigent does not know, so no key "
            "was pressed and it was stopped. Run 'copilot' in this folder in a terminal of your "
            "own and answer it there, or choose another execution mode. Then start the session "
            "again."
        )
    if composer and not composer.status:
        raise _not_supported(
            "GitHub Copilot's terminal was too low to show the permission mode, so it was "
            "stopped. Make the window taller and start the session again."
        )
    raise _not_supported(
        f"GitHub Copilot did not confirm the permission mode {modes.permission} with the "
        f"execution mode {modes.execution}, so it was stopped. Its own settings or your "
        "organization may not allow this mode. Choose another one, or start the session again."
    )


def log_records(events_file: Path, start: int, *kinds: str) -> Iterator[dict[str, Any]]:
    """Yield Copilot's records of *kinds* behind *start*, the newest first."""
    from omnigent._fork.copilot_native_state import _read_bytes

    try:
        lines = _read_bytes(events_file, start).splitlines(keepends=True)
    except OSError:
        return
    for line in reversed(lines):
        # The names also occur inside other records, so the record itself decides.
        if line.endswith(b"\n") and any(kind.encode() in line for kind in kinds):
            record = json.loads(line)
            if record.get("type") in kinds:
                yield record


def recorded_modes(events_file: Path) -> Modes:
    """Return the modes Copilot recorded last; it records each one that is not its default."""
    deadline = time.monotonic() + _RECORD_S
    while True:
        found: dict[str, dict[str, Any]] = {}
        for record in log_records(
            events_file, 0, "session.permissions_changed", "session.mode_changed"
        ):
            found.setdefault(record["type"], record["data"])
            if len(found) == 2:
                break
        permission = found.get("session.permissions_changed", {}).get("allowAllPermissionMode")
        if permission in _RECORDED_PERMISSION or time.monotonic() >= deadline:
            execution = found.get("session.mode_changed", {}).get("newMode")
            names = {shown: name for name, shown in _SHOWN_EXECUTION.items()}
            return Modes(
                _RECORDED_PERMISSION.get(str(permission), PERMISSION_MODES[0]),
                names.get(str(execution), EXECUTION_MODES[0]),
            )
        time.sleep(_POLL_S)


def loosened_since(events_file: Path, chosen: Modes, began: float) -> bool:
    """Whether a person typed a looser permission mode than *chosen* since *began*."""
    from omnigent._fork.copilot_native_review import _written_at

    last = next(log_records(events_file, 0, "session.permissions_changed"), None)
    if last is None or _written_at(last) < began:
        return False
    now = _RECORDED_PERMISSION.get(str(last["data"].get("allowAllPermissionMode")))
    looseness = PERMISSION_MODES.index
    # A mode this version does not know can be a looser one.
    return now is None or looseness(now) > looseness(chosen.permission)


def left_to_copilot(chosen: Modes, recorded: Modes) -> bool:
    """Whether Copilot may decide a call itself: in no looser mode than the chosen one."""
    looser_last = PERMISSION_MODES.index
    return 0 < looser_last(recorded.permission) <= looser_last(chosen.permission)
