"""One central setting per value type, none with a release flag, for the central settings tests."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Any

import pytest

from omnigent._fork import server_runner_settings
from omnigent._fork.central_settings import registry
from omnigent._fork.central_settings.registry import CentralSetting
from omnigent._fork.central_settings.value_types import Number, StringList, Text, ValueType
from omnigent.server.feature_flags import Feature


def _starts_with_a_letter(text: str) -> None:
    if not text[0].isalpha():
        raise ValueError("must start with a letter")


def _setting(
    name: str, value_type: ValueType, default: object, order: int, **extra: Any
) -> CentralSetting:
    return CentralSetting(
        name=name,
        title=name,
        description="",
        value_type=value_type,
        default_value=default,
        applies=registry.APPLIES_NEW_SESSIONS,
        host_delivered=True,
        env_var=f"OMNIGENT_SERVER_{name.upper()}",
        pin_config=("example", name),
        pin_env_var=f"OMNIGENT_PIN_{name.upper()}",
        resolve=registry.resolve_enforced_or_local,
        order=order,
        **extra,
    )


NUMBER = _setting("example_number", Number(minimum=0, maximum=500, unit="tokens"), 200, 1)
TEXT = _setting("example_text", Text(max_length=8, validator=_starts_with_a_letter), "label", 2)
CHOICE = _setting("example_choice", Text(), "low", 3, allowed_values=("low", "high"))
LIST = _setting("example_list", StringList(), (), 4)


@dataclass(frozen=True)
class ValueCase:
    """One type's setting, an accepted value in each of its forms, and what it refuses.

    :ivar given: The value an admin or config gives.
    :ivar stored: The stored, wire and Admin form (JSON).
    :ivar pin_text: The value as a pin environment variable.
    :ivar env_text: The value in the runner's environment.
    :ivar refused: Refused values, each with a part of its message.
    """

    setting: CentralSetting
    given: object
    stored: object
    pin_text: str
    env_text: str
    refused: tuple[tuple[object, str], ...]


VALUE_CASES = [
    pytest.param(case, id=case.setting.value_type.name if case.setting is not CHOICE else "choice")
    for case in (
        ValueCase(
            NUMBER,
            0,
            0,
            "0",
            "0",
            (
                ("300", "must be a whole number"),
                (1.5, "must be a whole number"),
                (True, "must be a whole number"),
                (None, "must be a whole number"),
                (-1, "must be at least 0"),
                (501, "must be at most 500"),
            ),
        ),
        ValueCase(
            TEXT,
            " cli-1 ",
            "cli-1",
            "cli-1",
            "cli-1",
            (
                (5, "must be text"),
                (" ", "must not be empty"),
                ("a\nb", "one line without control characters"),
                ("a\x00", "one line without control characters"),
                ("too-long-1", "must be at most 8 characters"),
                ("1st", "must start with a letter"),
            ),
        ),
        ValueCase(CHOICE, "high", "high", "high", "high", (("medium", "must be one of"),)),
        ValueCase(
            LIST,
            [" b ", "a", "", "b"],
            ["b", "a"],
            "b,a",
            '["b", "a"]',
            ((5, "must be a list"), ([1], "must be a list")),
        ),
    )
]


def flagged_settings() -> tuple[CentralSetting, ...]:
    """A setting that a release feature unlocks."""
    return (dataclasses.replace(LIST, name="flagged", order=0, feature=Feature.RUNNER_POOL),)


def register_only(monkeypatch: pytest.MonkeyPatch, *settings: CentralSetting) -> None:
    """Replace the registry with *settings* for one test."""
    monkeypatch.setattr(registry, "_registered", list(settings))
    monkeypatch.setattr(registry, "_frozen", None)
    monkeypatch.setattr(registry, "_by_name", {})
    launch_settings = server_runner_settings.launch_settings.__wrapped__
    monkeypatch.setattr(server_runner_settings, "launch_settings", launch_settings)
