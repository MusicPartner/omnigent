"""The value types a central setting can have: everything specific to one type is in its class.

A ``ValueError`` message reads after the setting's name, e.g. ``"must be true or false"``.
Standard library only.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar


class ValueType:
    """How one type is checked, sent to hosts and runners, and described to the Admin page.

    :cvar name: The ``value_type`` the Admin API reports.
    """

    name: ClassVar[str]

    def normalize(self, value: object) -> Any:
        """Return *value* in its stored form, or raise ``ValueError``."""
        raise NotImplementedError

    def parse(self, text: str) -> Any:
        """The value of an environment variable's *text*, or raise ``ValueError``."""
        return self.normalize(text)

    def pins_nothing(self, value: object) -> bool:  # noqa: ARG002
        """Whether a config or environment *value* counts as no pin at all."""
        return False

    def to_wire(self, value: Any) -> Any:
        """The launch-frame value."""
        return value

    def from_wire(self, raw: object) -> Any:
        """The stored value of a launch-frame value, or ``None`` when it is malformed."""
        try:
            return self.normalize(raw)
        except ValueError:
            return None

    def env_text(self, value: Any) -> str:
        """The runner environment form of an enforced value."""
        return str(value)

    def from_env(self, text: str) -> Any:
        """The value of a runner environment entry, or ``None`` when it is not a valid form."""
        try:
            return self.parse(text)
        except ValueError:
            return None

    def admin_fields(self) -> dict[str, object]:
        """The limits the Admin page shows next to the field."""
        return {}


@dataclass(frozen=True)
class Bool(ValueType):
    """On or off; ``1`` or ``0`` in an environment variable."""

    name = "bool"

    def normalize(self, value: object) -> bool:
        if not isinstance(value, bool):
            raise ValueError(f"must be true or false, not {value!r}")
        return value

    def parse(self, text: str) -> bool:
        if text not in ("0", "1"):
            raise ValueError(f"must be 1 or 0, not {text!r}")
        return text == "1"

    def env_text(self, value: Any) -> str:
        return "1" if value else "0"


BOOL = Bool()


@dataclass(frozen=True)
class Number(ValueType):
    """A whole number.

    :ivar minimum: The lowest value allowed, or ``None``.
    :ivar maximum: The highest value allowed, or ``None``.
    :ivar unit: The label shown after the number, e.g. ``"tokens"``.
    """

    name = "number"
    minimum: int | None = None
    maximum: int | None = None
    unit: str | None = None

    def normalize(self, value: object) -> int:
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError(f"must be a whole number, not {value!r}")
        if self.minimum is not None and value < self.minimum:
            raise ValueError(f"must be at least {self.minimum}, not {value}")
        if self.maximum is not None and value > self.maximum:
            raise ValueError(f"must be at most {self.maximum}, not {value}")
        return value

    def parse(self, text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            raise ValueError(f"must be a whole number, not {text!r}") from None
        return self.normalize(value)

    def admin_fields(self) -> dict[str, object]:
        return {"minimum": self.minimum, "maximum": self.maximum, "unit": self.unit}


@dataclass(frozen=True)
class Text(ValueType):
    """One line of text, never empty.

    :ivar max_length: The most characters allowed; bounded because a runner's environment is.
    :ivar validator: Raises ``ValueError`` for a value to refuse, with a message that reads
        after the setting's name, e.g. ``"must start with a letter"``.
    """

    name = "text"
    max_length: int = 1000
    validator: Callable[[str], None] | None = None

    def normalize(self, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError(f"must be text, not {value!r}")
        if not value.isprintable():
            raise ValueError("must be one line without control characters")
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        if len(text) > self.max_length:
            raise ValueError(f"must be at most {self.max_length} characters, not {len(text)}")
        if self.validator is not None:
            self.validator(text)
        return text

    def admin_fields(self) -> dict[str, object]:
        return {"max_length": self.max_length}


@dataclass(frozen=True)
class StringList(ValueType):
    """Text entries, from a list or a comma-separated string; blanks and repeats are dropped."""

    name = "string_list"

    def normalize(self, value: object) -> tuple[str, ...]:
        items = value.split(",") if isinstance(value, str) else value
        if not isinstance(items, (list, tuple)) or not all(isinstance(i, str) for i in items):
            raise ValueError(f"must be a list of text entries, not {value!r}")
        return tuple(dict.fromkeys(entry for item in items if (entry := item.strip())))

    def pins_nothing(self, value: object) -> bool:
        return not value

    def to_wire(self, value: Any) -> Any:
        return list(value)

    def env_text(self, value: Any) -> str:
        return json.dumps(self.to_wire(value))

    def from_env(self, text: str) -> tuple[str, ...] | None:
        try:
            return self.from_wire(json.loads(text))
        except ValueError:
            return None
