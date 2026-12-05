"""Windows owner claims also record the owner's creation time, so a reused PID is not trusted."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from omnigent._platform import IS_WINDOWS
from omnigent.native.owner_claim import OWNER_PID_FILENAME, OwnerClaim

CREATE_TIME_KEY = "create_time"
# Creation times are stored with millisecond precision; allow for rounding.
_CREATE_TIME_TOLERANCE_S = 1.0


@dataclass(frozen=True)
class TimedOwnerClaim(OwnerClaim):
    """An owner claim that also carries the owner's creation time, when recorded."""

    create_time: float | None = None


def _current_create_time(pid: int) -> float | None:
    from omnigent.inner._proc import process_create_time

    return process_create_time(pid)


def _recorded_create_time(directory: Path, filename: str) -> float | None:
    try:
        raw = (directory / filename).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    for line in raw.splitlines():
        key, _, value = line.strip().partition("=")
        if key == CREATE_TIME_KEY:
            try:
                return float(value)
            except ValueError:
                return None
    return None


def wrap_write_owner_claim(original: Callable[..., None]) -> Callable[..., None]:
    def write_owner_claim(directory: Path, *, filename: str = OWNER_PID_FILENAME) -> None:
        """Record the owner, plus its creation time on Windows."""
        original(directory, filename=filename)
        if not IS_WINDOWS:
            return
        create_time = _current_create_time(os.getpid())
        if create_time is None:
            return
        with (directory / filename).open("a", encoding="utf-8") as claim_file:
            claim_file.write(f"{CREATE_TIME_KEY}={create_time:.3f}\n")

    return write_owner_claim


def wrap_read_owner_claim(original: Callable[..., Any]) -> Callable[..., Any]:
    def read_owner_claim(directory: Path, *, filename: str = OWNER_PID_FILENAME) -> Any:
        """Read the claim, attaching the recorded creation time on Windows."""
        claim = original(directory, filename=filename)
        if claim is None or not IS_WINDOWS:
            return claim
        create_time = _recorded_create_time(directory, filename)
        if create_time is None:
            return claim
        return TimedOwnerClaim(claim.pid, claim.pid_ns, claim.boot_id, create_time)

    return read_owner_claim


def wrap_owner_is_gone(original: Callable[..., bool]) -> Callable[..., bool]:
    def owner_is_gone(claim: OwnerClaim, *, process_alive: Callable[[int], bool]) -> bool:
        """Also treat an owner whose PID now has a different creation time as gone."""
        recorded = getattr(claim, "create_time", None)
        if not IS_WINDOWS or recorded is None:
            return original(claim, process_alive=process_alive)

        def alive_and_same_process(pid: int) -> bool:
            if not process_alive(pid):
                return False
            current = _current_create_time(pid)
            # Unreadable time: keep the PID-only answer rather than risk a live owner.
            return current is None or abs(current - recorded) <= _CREATE_TIME_TOLERANCE_S

        return original(claim, process_alive=alive_and_same_process)

    return owner_is_gone
