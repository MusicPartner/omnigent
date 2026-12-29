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
import logging
import os
from dataclasses import dataclass
from typing import Any

from omnigent._fork.central_settings import registry, state
from omnigent._fork.patches import Patch, register
from omnigent._fork.server_app import AppStores, ForkServer, ServerPart, register_server_part

_logger = logging.getLogger(__name__)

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
    """Send *conn* the current values when its host advertises the capability."""
    if registry.CAP_CENTRAL_SETTINGS not in conn.hello.capabilities:
        return
    conn.enqueue(encode_frame(HostCentralSettingsFrame(central.host_values())))


def push_to_online_hosts(central: state.CentralSettings, host_registry: Any) -> None:
    """Send the current values to every connected host that advertises the capability."""
    for host_id in host_registry.online_host_ids():
        conn = host_registry.get(host_id)
        if conn is not None:
            push_to_host(central, conn)


def _build_settings(
    config: Any, feature_flags: Any, permission_store: Any | None, schema_kwargs: Any
) -> state.CentralSettings:
    from sqlalchemy.exc import SQLAlchemyError

    from omnigent.stores.central_settings_store import CentralSettingsStore

    store = (
        CentralSettingsStore(permission_store.storage_location, **schema_kwargs)
        if permission_store is not None
        else None
    )
    if store is not None:
        # /v1/info answers from the rows in memory, so a server that just started has them.
        try:
            store.read_all()
        except SQLAlchemyError:  # The next read that needs them asks the database again.
            _logger.warning("could not read the central settings at start", exc_info=True)
    return state.build_central_settings(
        config=config, environ=os.environ, store=store, feature_enabled=feature_flags.enabled
    )


def _mount_routes(server: ForkServer, app: Any, stores: AppStores) -> None:
    from omnigent._fork.central_settings.routes import create_central_settings_router

    app.include_router(
        create_central_settings_router(
            server.central_settings,
            auth_provider=stores.auth_provider,
            permission_store=server.permission_store,
        ),
        prefix="/v1",
        tags=["central settings"],
    )


def _add_frontend_features(server: ForkServer, features: dict[str, bool]) -> None:
    # The web shows the Central settings section while any of its settings is on.
    features["central_settings"] = server.central_settings.any_enabled()


register_server_part(
    ServerPart(
        "central settings",
        30,
        build_settings=_build_settings,
        install=_mount_routes,
        add_frontend_features=_add_frontend_features,
        host_connected=lambda server, conn: push_to_host(server.central_settings, conn),
    )
)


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


def forget_kept_values() -> None:
    """Forget the kept values; the state file is rewritten only when it held values."""
    if state.applied_values():
        state.apply_host_values({})


def wrap_encode_frame(original: Any, hello_type: type) -> Any:
    """Forget the kept values as each connect's hello is encoded; the server sends them again.

    A reconnect after the server turned a flag off gets no frame, so nothing stale applies.
    The host names its server first, so the values are kept apart from another server's.
    """

    @functools.wraps(original)
    def _encode_frame(self: Any, frame: Any) -> str:
        if isinstance(frame, hello_type):
            server_url = getattr(self, "_server_url", None)
            if server_url:
                state.use_server(server_url)
            forget_kept_values()
        return original(self, frame)

    return _encode_frame


def apply_frame_text(raw: str) -> None:
    """Apply *raw* when it is this kind; a malformed frame is ignored, as an unknown one is."""
    if HOST_FRAME_KIND not in raw:
        return
    msg = _json_object(raw)
    if msg is None or msg.get("kind") != HOST_FRAME_KIND:
        return
    try:
        frame = decode_frame_object(msg)
    except ValueError:
        return
    state.apply_host_values(frame.settings)


def wrap_connection_frames(original: Any) -> Any:
    """Apply this kind on the receive loop; the upstream dispatcher ignores the frame."""

    @functools.wraps(original)
    def _raise_connection_error_from_raw(self: Any, raw: str) -> None:
        original(self, raw)
        try:
            apply_frame_text(raw)
        except Exception:  # a settings fault must not drop the tunnel
            _logger.exception("Could not apply the server's central settings")

    return _raise_connection_error_from_raw


def _decode_host_frame(original: Any, module: Any) -> Any:
    return wrap_decode_host_frame(original)


def _connection_frames(original: Any, module: Any) -> Any:
    return wrap_connection_frames(original)


def _encode_frame(original: Any, module: Any) -> Any:
    return wrap_encode_frame(original, module.HostHelloFrame)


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
        "HostProcess._raise_connection_error_from_raw",
        _connection_frames,
        "1d53c9355aeb074f",
        "apply the server's central settings frame in the host process",
    )
)
register(
    Patch(
        "omnigent.host.connect",
        "HostProcess._encode_frame",
        _encode_frame,
        "033c01d3ae760977",
        "forget the kept central settings at each connect's hello, so a stale value cannot apply",
    )
)
