"""The central settings, what each one accepts, and the one precedence rule for each.

A setting is live only while its release feature is on. ``resolve(central, local)`` returns
the effective value: ``central`` is the enforced value, or ``None`` under ``host_decides``.
Standard library and the feature-flag module only, so runners and hosts import it cheaply.
"""

from __future__ import annotations

import json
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
CAP_AZURE_DEVOPS_SERVER = "azure_devops_server_config"

Resolver = Callable[[Any, Any], Any]


def _resolve_enforced_or_local(central: Any, local: Any) -> Any:
    """The enforced value replaces the local one."""
    return local if central is None else central


def _resolve_stricter_or_local(central: Any, local: Any) -> Any:
    """True is the stricter value: the host may tighten an enforced setting, never loosen it."""
    return local if central is None else bool(central or local)


def _resolve_union(central: Any, local: Any) -> Any:
    """The enforced host list joins the host's own list."""
    return tuple(dict.fromkeys((*local, *central))) if central is not None else local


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
    """

    name: str
    title: str
    description: str
    feature: Feature
    value_type: str
    modes: tuple[str, ...]
    default_value: Any
    allowed_values: tuple[Any, ...] | None
    stricter_locally: bool
    applies: str
    capability: str
    host_delivered: bool
    env_var: str
    pin_config: tuple[str, str] | None
    pin_env_var: str | None
    resolve: Resolver

    def normalize(self, value: object) -> Any:
        """Return *value* in its stored form, or raise ``ValueError`` when it is not allowed."""
        if self.value_type == "bool":
            if not isinstance(value, bool):
                raise ValueError(f"{self.name} must be true or false, not {value!r}")
            normalized: Any = value
        else:
            from omnigent.git_providers.azure_devops_server_config import split_entries

            if not isinstance(value, (list, tuple, str)):
                raise ValueError(f"{self.name} must be a list of host entries, not {value!r}")
            normalized = split_entries(value)
        if self.allowed_values is not None and normalized not in self.allowed_values:
            raise ValueError(f"{self.name} must be one of {list(self.allowed_values)!r}")
        return normalized

    def to_wire(self, value: Any) -> Any:
        """The launch-frame value: a bool as is, a host list as the server stamp object."""
        if self.value_type == "bool":
            return value
        return {"enabled": True, "hosts": list(value)}

    def from_wire(self, raw: object) -> Any:
        """The stored value of a launch-frame value, or ``None`` when it is malformed."""
        if self.value_type == "bool":
            return raw if isinstance(raw, bool) else None
        from omnigent.git_providers.azure_devops_server_config import split_entries

        if not isinstance(raw, dict) or raw.get("enabled") is not True:
            return None
        return split_entries(raw.get("hosts"))

    def env_text(self, value: Any) -> str:
        """The runner environment form of an enforced value."""
        if self.value_type == "bool":
            return "1" if value else "0"
        return json.dumps(self.to_wire(value))

    def from_env(self, text: str) -> Any:
        """The value of a runner environment entry, or ``None`` when it is not a valid form."""
        if self.value_type == "bool":
            return {"1": True, "0": False}.get(text)
        try:
            return self.from_wire(json.loads(text))
        except ValueError:
            return None


SETTINGS: tuple[CentralSetting, ...] = (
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
        resolve=_resolve_stricter_or_local,
    ),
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
        resolve=_resolve_enforced_or_local,
    ),
    CentralSetting(
        name="azure_devops_server",
        title="Azure DevOps Server hosts",
        description=(
            "On-premises Azure DevOps Server hosts that every runner recognizes, added to each "
            "host's own list."
        ),
        feature=Feature.AZURE_DEVOPS_SERVER,
        value_type="string_list",
        modes=MODES,
        default_value=(),
        allowed_values=None,
        stricter_locally=False,
        applies=APPLIES_NEW_SESSIONS,
        capability=CAP_AZURE_DEVOPS_SERVER,
        host_delivered=True,
        env_var="OMNIGENT_SERVER_AZURE_DEVOPS_SERVER",
        pin_config=("azure_devops", "server_hosts"),
        pin_env_var="OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS",
        resolve=_resolve_union,
    ),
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
        resolve=_resolve_stricter_or_local,
    ),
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
        resolve=_resolve_enforced_or_local,
    ),
)

_BY_NAME: dict[str, CentralSetting] = {setting.name: setting for setting in SETTINGS}


def setting_named(name: str) -> CentralSetting | None:
    """The setting called *name*, or ``None``."""
    return _BY_NAME.get(name)


def effective_value(name: str, local: Any, central: Any) -> Any:
    """The effective value of setting *name*, given its enforced *central* value or ``None``."""
    setting = _BY_NAME[name]
    return setting.resolve(central, local)
