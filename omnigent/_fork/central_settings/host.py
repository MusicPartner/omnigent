"""Host process: the server pushes its enforced values, and the host keeps them.

The server sends a ``host.central_settings`` frame to hosts that advertise
:data:`~omnigent._fork.central_settings.registry.CAP_CENTRAL_SETTINGS`: after the host's
hello and after each change. Hosts without the capability raise on unknown frame kinds, so
they never receive one. The host applies the frame in memory and to a state file, so the next
host or CLI start applies the same values before any server message arrives.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
import json
from dataclasses import dataclass
from typing import Any

from omnigent._fork.central_settings import registry, state
from omnigent._fork.patches import Patch, register

HOST_FRAME_KIND = "host.central_settings"


@dataclass(frozen=True)
class HostCentralSettingsFrame:
    """Server to host: the enforced host-delivered values, a full snapshot.

    :ivar settings: Setting name to its value. A setting absent here is not enforced.
    """

    settings: dict[str, Any]


def encode_frame(frame: HostCentralSettingsFrame) -> str:
    """The JSON wire form of *frame*."""
    from omnigent.host.frames import _encode_payload

    return _encode_payload({"kind": HOST_FRAME_KIND, "settings": frame.settings})


def decode_frame_object(msg: dict[str, Any]) -> HostCentralSettingsFrame:
    """Decode a parsed frame object; unknown names are skipped for forward compatibility.

    :raises ValueError: ``settings`` is not an object, or a known setting's value is invalid.
    """
    raw = msg.get("settings")
    if not isinstance(raw, dict):
        raise ValueError("'settings' must be an object")
    settings: dict[str, Any] = {}
    for name, value in raw.items():
        setting = registry.setting_named(name)
        if setting is None or not setting.host_delivered:
            continue
        settings[name] = setting.normalize(value)
    return HostCentralSettingsFrame(settings)


def push_to_host(central: state.CentralSettings, conn: Any) -> None:
    """Send *conn* the current values when its host advertises the capability.

    Sends nothing while every central setting's feature is off, so a deployment that never
    turned one on adds no frames.
    """
    if not central.any_enabled():
        return
    if registry.CAP_CENTRAL_SETTINGS not in conn.hello.capabilities:
        return
    conn.enqueue(encode_frame(HostCentralSettingsFrame(central.host_values())))


def push_to_online_hosts(central: state.CentralSettings, host_registry: Any) -> None:
    """Send the current values to every connected host that advertises the capability."""
    for host_id in host_registry.online_host_ids():
        conn = host_registry.get(host_id)
        if conn is not None:
            push_to_host(central, conn)


def _json_object(text: str) -> dict[str, Any] | None:
    try:
        msg = json.loads(text)
    except ValueError:
        return None
    return msg if isinstance(msg, dict) else None


def wrap_decode_host_frame(original: Any) -> Any:
    """Decode this kind as well; other frames take the original path with no extra parsing."""

    @functools.wraps(original)
    def decode_host_frame(text: str) -> Any:
        try:
            return original(text)
        except ValueError as error:
            msg = _json_object(text)
            if msg is None or msg.get("kind") != HOST_FRAME_KIND:
                raise error from None
            return decode_frame_object(msg)

    return decode_host_frame


def wrap_serve_frames(original: Any) -> Any:
    """Forget the kept values before each connect; the server sends them again after the hello.

    A reconnect after the server turned a flag off gets no frame, so nothing stale applies.
    The state file is rewritten only when it held values.
    """

    @functools.wraps(original)
    async def _serve_frames(self: Any, *args: Any, **kwargs: Any) -> None:
        if state.applied_values():
            state.apply_host_values({})
        await original(self, *args, **kwargs)

    return _serve_frames


def wrap_dispatch_host_frame(original: Any) -> Any:
    """Apply this kind in place; every other frame goes to the upstream dispatcher."""

    @functools.wraps(original)
    async def _dispatch_host_frame(self: Any, *args: Any, **kwargs: Any) -> None:
        frame = args[1] if len(args) > 1 else kwargs.get("frame")
        if isinstance(frame, HostCentralSettingsFrame):
            state.apply_host_values(frame.settings)
            return
        await original(self, *args, **kwargs)

    return _dispatch_host_frame


def _decode_host_frame(original: Any, module: Any) -> Any:
    return wrap_decode_host_frame(original)


def _dispatch_host_frame(original: Any, module: Any) -> Any:
    return wrap_dispatch_host_frame(original)


def _serve_frames(original: Any, module: Any) -> Any:
    return wrap_serve_frames(original)


register(
    Patch(
        "omnigent.host.frames",
        "decode_host_frame",
        _decode_host_frame,
        "6102a7ae10f469d5",
        "accept the server's central settings frame on hosts that advertise the capability",
    )
)
register(
    Patch(
        "omnigent.host.connect",
        "HostProcess._dispatch_host_frame",
        _dispatch_host_frame,
        "f6fe930367cbccc8",
        "apply the server's central settings frame in the host process",
    )
)
register(
    Patch(
        "omnigent.host.connect",
        "HostProcess._serve_frames",
        _serve_frames,
        "7701343126cf3427",
        "forget the kept central settings before each connect, so a stale value cannot apply",
    )
)
