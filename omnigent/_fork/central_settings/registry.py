"""The central settings framework: what a setting declares and its one precedence rule.

A feature registers its settings with :func:`register` while its topic module imports. The
first lookup freezes the registry, so a later ``register`` raises. A setting that names a
release feature is live only while that feature is on. ``resolve(central, local)`` returns the
effective value: ``central`` is the enforced value, or ``None`` under ``host_decides``.
Values are not secret: admins, hosts and runners read them. Never register a secret.
Standard library and the feature-flag module only, so runners and hosts import it cheaply.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from omnigent._fork.central_settings.value_types import BOOL, ValueType
from omnigent.server.feature_flags import Feature

HOST_DECIDES = "host_decides"
ENFORCED = "enforced"
MODES = (HOST_DECIDES, ENFORCED)
APPLIES_NEW_SESSIONS = "new_sessions"
APPLIES_NOW = "now"

# Host capability: the host applies the server's host-delivered values. A setting may name
# its own capability when a host stamps it into the runners it launches.
CAP_CENTRAL_SETTINGS = "central_settings"

Resolver = Callable[[Any, Any], Any]


def resolve_enforced_or_local(central: Any, local: Any) -> Any:
    """The enforced value replaces the local one."""
    return local if central is None else central


def resolve_stricter_or_local(central: Any, local: Any) -> Any:
    """True is the stricter value: the host may tighten an enforced setting, never loosen it."""
    return local if central is None else bool(central or local)


@dataclass(frozen=True)
class CentralSetting:
    """One setting an operator decides centrally.

    :ivar name: Key in the store, config pins and launch frame, e.g. ``"outbound_privacy"``.
    :ivar feature: The release feature that unlocks the setting; off hides it entirely.
        ``None`` means always available.
    :ivar value_type: The type and its limits, e.g. ``Number(minimum=1, unit="tokens")``.
    :ivar modes: The modes an operator may choose.
    :ivar default_value: The value shown while nothing is enforced; must itself be allowed.
    :ivar allowed_values: The values an operator may enforce, or ``None`` for any value. On a
        text setting the Admin page offers them as a choice.
    :ivar stricter_locally: Whether a host may keep a stricter local value than the enforced one.
    :ivar applies: ``"now"`` when hosts apply the change at once, else ``"new_sessions"``.
    :ivar capability: Host capability a host advertises when it applies the setting.
    :ivar host_delivered: Whether the server also sends the value to hosts (host frame).
    :ivar env_var: Runner environment variable that carries the enforced value.
    :ivar pin_config: ``(section, key)`` of a legacy server config key that also pins the setting.
    :ivar pin_env_var: Environment variable that pins the setting and wins over its config key.
    :ivar refusal: Says why a well-formed value is not used, or ``None`` when it is. Such a
        value cannot be saved; one that is already set stays visible with this reason.
    :ivar resolve: ``resolve(central, local) -> effective``.
    :ivar order: Position in the Admin list and host capability list, lowest first.
    """

    name: str
    title: str
    description: str
    default_value: Any
    applies: str
    env_var: str
    resolve: Resolver
    order: int
    feature: Feature | None = None
    value_type: ValueType = BOOL
    allowed_values: tuple[Any, ...] | None = None
    modes: tuple[str, ...] = MODES
    stricter_locally: bool = False
    capability: str = CAP_CENTRAL_SETTINGS
    host_delivered: bool = False
    pin_config: tuple[str, str] | None = None
    pin_env_var: str | None = None
    refusal: Callable[[Any], str | None] | None = None

    def normalize(self, value: object) -> Any:
        """Return *value* in its stored form, or raise ``ValueError`` when it is not allowed."""
        return self._checked(self.value_type.normalize, value)

    def parse(self, text: str) -> Any:
        """The value of a pin environment variable, or raise ``ValueError``."""
        return self._checked(self.value_type.parse, text)

    def refused(self, mode: str, value: Any) -> str | None:
        """Why the *value* set in *mode* is not used, or ``None``."""
        return self.refusal(value) if self.refusal is not None and mode == ENFORCED else None

    def _checked(self, convert: Callable[[Any], Any], value: object) -> Any:
        try:
            converted = convert(value)
        except ValueError as error:
            raise ValueError(f"{self.name} {error}") from error
        if self.allowed_values is not None and converted not in self.allowed_values:
            raise ValueError(f"{self.name} must be one of {list(self.allowed_values)!r}")
        return converted


_registered: list[CentralSetting] = []
_frozen: tuple[CentralSetting, ...] | None = None
_by_name: dict[str, CentralSetting] = {}


def register(setting: CentralSetting) -> None:
    """Add *setting*; every feature registers before the first lookup or delivery snapshot."""
    if _frozen is not None:
        raise RuntimeError("central settings already frozen")
    _registered.append(setting)


def settings() -> tuple[CentralSetting, ...]:
    """Every registered setting in Admin order; the first call closes registration."""
    global _frozen, _by_name
    if _frozen is None:
        _frozen = tuple(sorted(_registered, key=lambda setting: setting.order))
        _by_name = {setting.name: setting for setting in _frozen}
    return _frozen


def setting_named(name: str) -> CentralSetting | None:
    """The setting called *name*, or ``None``."""
    settings()
    return _by_name.get(name)


def effective_value(name: str, local: Any, central: Any) -> Any:
    """The effective value of setting *name*, given its enforced *central* value or ``None``."""
    settings()
    return _by_name[name].resolve(central, local)
