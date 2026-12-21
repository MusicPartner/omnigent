"""The central settings framework: what a setting declares and its one precedence rule.

A feature registers its settings with :func:`register` while its topic module imports. The
first lookup freezes the registry, so a later ``register`` raises. A setting is live only
while its release feature is on. ``resolve(central, local)`` returns the effective value:
``central`` is the enforced value, or ``None`` under ``host_decides``.
Standard library and the feature-flag module only, so runners and hosts import it cheaply.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from omnigent.server.feature_flags import Feature

HOST_DECIDES = "host_decides"
ENFORCED = "enforced"
MODES = (HOST_DECIDES, ENFORCED)
APPLIES_NEW_SESSIONS = "new_sessions"
APPLIES_NOW = "now"

# Host capabilities. A host advertising one stamps the matching setting into its runners.
CAP_CENTRAL_SETTINGS = "central_settings"
CAP_ACP_POLICY_ALL_TOOLS = "acp_policy_all_tools_setting"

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
    :ivar value_type: ``"bool"`` or ``"string_list"``.
    :ivar modes: The modes an operator may choose.
    :ivar default_value: The value shown while nothing is enforced.
    :ivar allowed_values: The values an operator may enforce, or ``None`` for any value.
    :ivar stricter_locally: Whether a host may keep a stricter local value than the enforced one.
    :ivar applies: ``"now"`` when hosts apply the change at once, else ``"new_sessions"``.
    :ivar capability: Host capability a host advertises when it applies the setting.
    :ivar host_delivered: Whether the server also sends the value to hosts (host frame).
    :ivar env_var: Runner environment variable that carries the enforced value.
    :ivar pin_config: ``(section, key)`` of a legacy server config key that also pins the setting.
    :ivar pin_env_var: Environment variable that pins the setting and wins over its config key.
    :ivar resolve: ``resolve(central, local) -> effective``.
    :ivar order: Position in the Admin list and host capability list, lowest first.
    """

    name: str
    title: str
    description: str
    feature: Feature
    default_value: Any
    allowed_values: tuple[Any, ...] | None
    applies: str
    env_var: str
    resolve: Resolver
    order: int
    value_type: str = "bool"
    modes: tuple[str, ...] = MODES
    stricter_locally: bool = False
    capability: str = CAP_CENTRAL_SETTINGS
    host_delivered: bool = False
    pin_config: tuple[str, str] | None = None
    pin_env_var: str | None = None

    def normalize(self, value: object) -> Any:
        """Return *value* in its stored form, or raise ``ValueError`` when it is not allowed."""
        if not isinstance(value, bool):
            raise ValueError(f"{self.name} must be true or false, not {value!r}")
        if self.allowed_values is not None and value not in self.allowed_values:
            raise ValueError(f"{self.name} must be one of {list(self.allowed_values)!r}")
        return value

    def to_wire(self, value: Any) -> Any:
        """The launch-frame value."""
        return value

    def from_wire(self, raw: object) -> Any:
        """The stored value of a launch-frame value, or ``None`` when it is malformed."""
        return raw if isinstance(raw, bool) else None

    def env_text(self, value: Any) -> str:
        """The runner environment form of an enforced value."""
        return "1" if value else "0"

    def from_env(self, text: str) -> Any:
        """The value of a runner environment entry, or ``None`` when it is not a valid form."""
        return {"1": True, "0": False}.get(text)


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


register(
    CentralSetting(
        name="outbound_privacy",
        title="Outbound privacy",
        description=(
            "Stop Omnigent usage telemetry and update checks on every host, and Claude Code, "
            "Codex and Copilot CLI telemetry and self-update traffic in every runner."
        ),
        feature=Feature.OUTBOUND_PRIVACY,
        value_type="bool",
        modes=MODES,
        default_value=True,
        allowed_values=(True,),
        stricter_locally=True,
        applies=APPLIES_NOW,
        capability=CAP_CENTRAL_SETTINGS,
        host_delivered=True,
        env_var="OMNIGENT_SERVER_OUTBOUND_PRIVACY",
        pin_config=None,
        pin_env_var=None,
        resolve=resolve_stricter_or_local,
        order=10,
    )
)
register(
    CentralSetting(
        name="acp_policy_all_tools",
        title="Copilot CLI tool calls to policies",
        description=(
            "Send every Copilot CLI (ACP) tool call to tool-call policies. Enforced on or off "
            "for all runners; host decides keeps each host's own setting."
        ),
        feature=Feature.ACP_POLICY_ALL_TOOLS,
        value_type="bool",
        modes=MODES,
        default_value=False,
        allowed_values=(True, False),
        stricter_locally=False,
        applies=APPLIES_NEW_SESSIONS,
        capability=CAP_ACP_POLICY_ALL_TOOLS,
        host_delivered=False,
        env_var="OMNIGENT_SERVER_ACP_POLICY_ALL_TOOLS",
        pin_config=("acp_policy", "all_tools"),
        pin_env_var=None,
        resolve=resolve_enforced_or_local,
        order=20,
    )
)
register(
    CentralSetting(
        name="credentials_fail_closed",
        title="Fail closed on unreadable credentials",
        description=(
            "Block a Cursor, Copilot or Antigravity session whose stored key cannot be read, "
            "instead of running it on an inherited key."
        ),
        feature=Feature.CREDENTIALS_FAIL_CLOSED,
        value_type="bool",
        modes=MODES,
        default_value=True,
        allowed_values=(True,),
        stricter_locally=True,
        applies=APPLIES_NEW_SESSIONS,
        capability=CAP_CENTRAL_SETTINGS,
        host_delivered=False,
        env_var="OMNIGENT_SERVER_CREDENTIALS_FAIL_CLOSED",
        pin_config=None,
        pin_env_var=None,
        resolve=resolve_stricter_or_local,
        order=40,
    )
)
register(
    CentralSetting(
        name="request_secret",
        title="Secret request tool",
        description="Offer the request_secret tool to agents on every runner.",
        feature=Feature.REQUEST_SECRET,
        value_type="bool",
        modes=MODES,
        default_value=False,
        allowed_values=(True, False),
        stricter_locally=False,
        applies=APPLIES_NEW_SESSIONS,
        capability=CAP_CENTRAL_SETTINGS,
        host_delivered=False,
        env_var="OMNIGENT_SERVER_REQUEST_SECRET",
        pin_config=None,
        pin_env_var=None,
        resolve=resolve_enforced_or_local,
        order=50,
    )
)
