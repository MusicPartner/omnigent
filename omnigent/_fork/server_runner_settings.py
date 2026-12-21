"""Server settings that ride the launch-runner frame into the runner's environment.

The server adds each central setting's enforced value as a top-level key of the
``host.launch_runner`` frame. The host keeps the accepted values per binding token when it
decodes the frame and writes them into that runner's environment when it builds it. The keys
and their wire forms come from :func:`omnigent._fork.central_settings.registry.settings`;
a setting that is not enforced sends nothing.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
import logging
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from omnigent._fork.central_settings import registry, state
from omnigent._fork.patches import Patch, register

_LOGGER = logging.getLogger(__name__)
_LAUNCH_RUNNER_KIND = "host.launch_runner"
# Launches whose runner environment was never built (a failed launch) are dropped oldest first;
# the cap is far above any realistic number of concurrent launches.
_MAX_PENDING = 4096


@dataclass(frozen=True)
class Setting:
    """One server setting sent to runners.

    :ivar key: Top-level key on the launch-runner frame, e.g. ``"acp_policy_all_tools"``.
    :ivar server_value: This server's wire value, or ``None`` to send nothing.
    :ivar accept: The value a host takes from the frame, or ``None`` when malformed.
    :ivar runner_env: Runner environment entries for an accepted value.
    """

    key: str
    server_value: Callable[[], object | None]
    accept: Callable[[object], object | None]
    runner_env: Callable[[object], dict[str, str]]


def _server_wire_value(setting: registry.CentralSetting) -> Callable[[], object | None]:
    def server_value() -> object | None:
        value = state.central_value(setting.name)
        return None if value is None else setting.to_wire(value)

    return server_value


def _runner_env(setting: registry.CentralSetting) -> Callable[[object], dict[str, str]]:
    def runner_env(value: object) -> dict[str, str]:
        return {setting.env_var: setting.env_text(value)}

    return runner_env


@functools.cache
def launch_settings() -> tuple[Setting, ...]:
    """The launch-frame form of every registered setting; the first call closes registration."""
    return tuple(
        Setting(
            key=setting.name,
            server_value=_server_wire_value(setting),
            accept=setting.from_wire,
            runner_env=_runner_env(setting),
        )
        for setting in registry.settings()
    )


_pending: OrderedDict[str, dict[str, object]] = OrderedDict()


def add_to_launch_payload(payload: dict[str, Any]) -> None:
    """Add this server's enforced values to a launch-runner payload, keeping present keys."""
    if payload.get("kind") != _LAUNCH_RUNNER_KIND:
        return
    for setting in launch_settings():
        if setting.key in payload:
            continue
        value = setting.server_value()
        if value is not None:
            payload[setting.key] = value


def remember(binding_token: str, msg: dict[str, Any]) -> None:
    """Keep the accepted settings of a decoded launch frame for its runner's environment."""
    accepted: dict[str, object] = {}
    for setting in launch_settings():
        value = setting.accept(msg.get(setting.key))
        if value is not None:
            accepted[setting.key] = value
    _pending.pop(binding_token, None)
    if not accepted:
        return
    _pending[binding_token] = accepted
    while len(_pending) > _MAX_PENDING:
        _pending.popitem(last=False)
        _LOGGER.warning(
            "dropped server runner settings for a launch that never built its environment"
        )


def take(binding_token: str | None) -> dict[str, str]:
    """Return and forget the runner environment entries for *binding_token*, or ``{}``."""
    if binding_token is None:
        return {}
    accepted = _pending.pop(binding_token, None)
    if not accepted:
        return {}
    by_key = {setting.key: setting for setting in launch_settings()}
    env: dict[str, str] = {}
    for key, value in accepted.items():
        env.update(by_key[key].runner_env(value))
    return env


def wrap_build_runner_env(original: Callable[..., Any]) -> Callable[..., Any]:
    """Add the server settings remembered for the launch's binding token to its environment."""

    @functools.wraps(original)
    def _build_runner_env(*args: Any, **kwargs: Any) -> Any:
        env = original(*args, **kwargs)
        env.update(take(kwargs.get("binding_token")))
        return env

    return _build_runner_env


def _encode_payload(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def wrapper(payload: dict[str, Any]) -> str:
        add_to_launch_payload(payload)
        return original(payload)

    return wrapper


def _decode_launch_runner(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def wrapper(msg: dict[str, Any]) -> Any:
        frame = original(msg)
        remember(frame.binding_token, msg)
        return frame

    return wrapper


def advertise_capability(capabilities: list[str]) -> list[str]:
    """Add the capabilities of the settings this host stamps to *capabilities* in place."""
    for capability in dict.fromkeys(setting.capability for setting in registry.settings()):
        if capability not in capabilities:
            capabilities.append(capability)
    return capabilities


def _send_text(original: Any, module: Any) -> Any:
    from omnigent.server import fork_acp_policy_host_gate

    return fork_acp_policy_host_gate.wrap_send_text(original)


register(
    Patch(
        "omnigent.host.frames",
        "_encode_payload",
        _encode_payload,
        "a93f27c4c208f06a",
        "send the server's runner settings on every launch-runner frame",
    )
)
register(
    Patch(
        "omnigent.host.frames",
        "_decode_launch_runner",
        _decode_launch_runner,
        "d218fa735252885a",
        "keep the server's runner settings from a launch-runner frame for its runner",
    )
)
register(
    Patch(
        "omnigent.server.host_registry",
        "HostRegistry.send_text",
        _send_text,
        "3d448b427d86cc64",
        "refuse ACP launches to hosts that cannot apply the server's acp_policy.all_tools",
    )
)
