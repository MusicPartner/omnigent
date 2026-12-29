"""What each process applies for a central setting, and the server's own view of them.

The server builds a :class:`CentralSettings` when the app is built and registers it with
:func:`configure_server`. A host keeps the values the server pushed in small files under the
state directory, so the next CLI or host start applies them too: one file per server, which the
host and its runners read, and the shared file of earlier releases, which a process that knows
no server reads. A runner reads the value the server stamped into its environment at launch.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent import windows_file_locks
from omnigent._fork.central_settings import registry
from omnigent._fork.central_settings.registry import (
    ENFORCED,
    HOST_DECIDES,
    MODES,
    CentralSetting,
)
from omnigent.server.feature_flags import Feature

if TYPE_CHECKING:
    from omnigent.stores.central_settings_store import CentralSettingsStore, StoredSetting

_LOGGER = logging.getLogger(__name__)
CONFIG_SECTION = "central_settings"
APPLIED_FILE_NAME = "central_settings.json"
APPLIED_DIR_NAME = "central_settings"


SOURCE_SERVER_CONFIG = "Set by the server configuration"
SOURCE_SERVER_ENVIRONMENT = "Set by the server environment"


@dataclass(frozen=True)
class Pin:
    """A value the server config or environment fixes; the UI shows it read-only.

    :ivar mode: ``host_decides`` or ``enforced``.
    :ivar value: The enforced value, or ``None`` when the mode is ``host_decides``.
    :ivar source: Where the pin comes from, e.g. ``"Set by the server configuration"``.
    :ivar key: The config key or environment variable that holds the pin, shown as code.
    """

    mode: str
    value: Any
    source: str
    key: str

    @property
    def reason(self) -> str:
        """The sentence the admin sees, e.g. ``"Set by the server configuration (...)."``."""
        return f"{self.source} ({self.key})."


class CentralSettingError(Exception):
    """Base class; the route maps each subclass to a status code."""


class UnknownSettingError(CentralSettingError):
    """No such setting, or its release feature is off (404)."""


class PinnedSettingError(CentralSettingError):
    """The server config or environment fixes the setting (409)."""


class InvalidSettingError(CentralSettingError):
    """The mode or value is not allowed for the setting (422)."""


class StoreUnavailableError(CentralSettingError):
    """This server has no database to keep central settings in (503)."""


def _pin_from_config(setting: CentralSetting, config: Mapping[str, object]) -> Pin | None:
    """The pin from ``central_settings.<name>`` or the setting's legacy config key."""
    section = config.get(CONFIG_SECTION)
    named = section.get(setting.name) if isinstance(section, Mapping) else None
    legacy: object | None = None
    legacy_key_path = ""
    if setting.pin_config is not None:
        legacy_section, legacy_key = setting.pin_config
        raw_section = config.get(legacy_section)
        if isinstance(raw_section, Mapping):
            legacy = raw_section.get(legacy_key)
        legacy_key_path = f"{legacy_section}.{legacy_key}"
    if named is not None and legacy is not None:
        raise ValueError(
            f"{CONFIG_SECTION}.{setting.name} and its legacy key both set {setting.name}; keep one"
        )
    if named is None and legacy is None:
        return None
    if legacy is not None:
        if setting.value_type.pins_nothing(legacy):
            return None
        return Pin(ENFORCED, setting.normalize(legacy), SOURCE_SERVER_CONFIG, legacy_key_path)
    key_path = f"{CONFIG_SECTION}.{setting.name}"
    if isinstance(named, Mapping):
        mode = named.get("mode")
        if mode not in MODES:
            raise ValueError(f"{CONFIG_SECTION}.{setting.name}.mode must be one of {MODES}")
        if mode == ENFORCED and named.get("value") is None:
            raise ValueError(f"{CONFIG_SECTION}.{setting.name} enforced needs a value")
        # A host_decides pin ignores any value, so it must not stop the server starting.
        value = setting.normalize(named["value"]) if mode == ENFORCED else None
        return Pin(mode, value, SOURCE_SERVER_CONFIG, key_path)
    return Pin(ENFORCED, setting.normalize(named), SOURCE_SERVER_CONFIG, key_path)


def load_pins(config: Mapping[str, object], environ: Mapping[str, str]) -> dict[str, Pin]:
    """The settings the server config or environment fixes, keyed by name.

    The environment wins over the config for a setting that names one. A pin on a setting
    whose release feature is off is kept but has no effect.

    :raises ValueError: a pin has the wrong type, mode or value, or two keys name one setting.
    """
    section = config.get(CONFIG_SECTION)
    if section is not None and not isinstance(section, Mapping):
        raise ValueError(f"{CONFIG_SECTION} in the server config must be a mapping")
    pins: dict[str, Pin] = {}
    for setting in registry.settings():
        if setting.pin_env_var is not None and environ.get(setting.pin_env_var, "").strip():
            value = setting.parse(environ[setting.pin_env_var])
            if not setting.value_type.pins_nothing(value):
                pins[setting.name] = Pin(
                    ENFORCED,
                    value,
                    SOURCE_SERVER_ENVIRONMENT,
                    setting.pin_env_var,
                )
                continue
        pin = _pin_from_config(setting, config)
        if pin is not None:
            pins[setting.name] = pin
    return pins


@functools.cache
def _warn_refused_once(name: str, reason: str) -> None:
    """Log once per process: a value is read again at every launch."""
    _LOGGER.warning("central setting %s: %s", name, reason)


class CentralSettings:
    """The server's view: release flags, config pins and the stored values."""

    def __init__(
        self,
        *,
        store: CentralSettingsStore | None,
        feature_enabled: Callable[[Feature], bool],
        pins: Mapping[str, Pin],
    ) -> None:
        self._store = store
        self._feature_enabled = feature_enabled
        self._pins = dict(pins)
        for name in self._pins:
            setting = registry.setting_named(name)
            feature = setting.feature if setting is not None else None
            if feature is not None and not feature_enabled(feature):
                _LOGGER.warning(
                    "central setting %s is pinned but its feature %s is off; it has no effect",
                    name,
                    feature.value,
                )
            elif setting is not None:
                self._warn_refused(setting, pins[name].mode, pins[name].value)

    @staticmethod
    def _warn_refused(setting: CentralSetting, mode: str, value: Any) -> None:
        reason = setting.refused(mode, value)
        if reason is not None:
            _warn_refused_once(setting.name, reason)

    def setting_enabled(self, setting: CentralSetting) -> bool:
        """Whether the setting has no release feature, or that feature is on for this server."""
        return setting.feature is None or self._feature_enabled(setting.feature)

    def any_enabled(self) -> bool:
        """Whether at least one central setting is live on this server."""
        return any(self.setting_enabled(setting) for setting in registry.settings())

    def enforced_value(self, name: str, *, cached: bool = False) -> Any | None:
        """The enforced value of *name*, or ``None`` when hosts decide or the feature is off.

        :param cached: Answer from the rows already read, for a caller on the event loop.
        """
        setting = registry.setting_named(name)
        if setting is None or not self.setting_enabled(setting):
            return None
        pin = self._pins.get(name)
        if pin is not None:
            return pin.value if pin.mode == ENFORCED else None
        if self._store is None:
            return None
        rows = (self._store.cached() or {}) if cached else self._store.read_all()
        stored = rows.get(name)
        if stored is None or stored.mode != ENFORCED:
            return None
        self._warn_refused(setting, stored.mode, stored.value)
        return stored.value

    def known(self, name: str) -> bool:
        """Whether a *cached* answer for *name* rests on a pin or on rows that were read."""
        return name in self._pins or self._store is None or self._store.cached() is not None

    async def load_for_launch(self) -> None:
        """Refresh the rows a launch frame needs, off the event loop, before it is encoded.

        The store queries only when its cache time has passed or a setting was saved.
        """
        import asyncio

        if self._store is not None:
            await asyncio.to_thread(self._store.read_all)

    def host_values(self) -> dict[str, Any]:
        """The enforced values hosts apply, keyed by name (the host frame's payload)."""
        values: dict[str, Any] = {}
        for setting in registry.settings():
            if not setting.host_delivered:
                continue
            value = self.enforced_value(setting.name)
            if value is not None:
                values[setting.name] = list(value) if isinstance(value, tuple) else value
        return values

    def current(self, setting: CentralSetting) -> tuple[str, Any, Pin | None]:
        """The mode, the value (the default when none is set) and the pin of *setting*."""
        pin = self._pins.get(setting.name)
        if pin is not None:
            return pin.mode, pin.value if pin.value is not None else setting.default_value, pin
        stored = self._store.read_all().get(setting.name) if self._store is not None else None
        if stored is None:
            return HOST_DECIDES, setting.default_value, None
        return stored.mode, stored.value, None

    def set_value(
        self,
        name: str,
        *,
        mode: str,
        value: object,
        actor: str | None,
        require_admin: bool,
    ) -> StoredSetting:
        """Store a new mode and value for *name*, on behalf of *actor*.

        :raises UnknownSettingError: no such setting, or its feature is off.
        :raises PinnedSettingError: the server config or environment fixes it.
        :raises InvalidSettingError: the mode or value is not allowed.
        :raises StoreUnavailableError: this server keeps no central settings.
        """
        setting = registry.setting_named(name)
        if setting is None or not self.setting_enabled(setting):
            raise UnknownSettingError(f"no central setting {name!r}")
        pin = self._pins.get(name)
        if pin is not None:
            raise PinnedSettingError(pin.reason)
        if mode not in setting.modes:
            raise InvalidSettingError(f"mode must be one of {list(setting.modes)!r}")
        try:
            normalized = setting.normalize(value)
        except ValueError as exc:
            raise InvalidSettingError(str(exc)) from exc
        refusal = setting.refused(mode, normalized)
        if refusal is not None:
            raise InvalidSettingError(refusal)
        if self._store is None:
            raise StoreUnavailableError("this server keeps no central settings")
        stored_value = list(normalized) if isinstance(normalized, tuple) else normalized
        previous = self._store.write(
            name, mode=mode, value=stored_value, actor=actor, require_admin=require_admin
        )
        _LOGGER.info(
            "central setting %s changed by %s: %s -> %s",
            name,
            actor or "local",
            _describe(previous.mode, previous.value) if previous else "unset",
            _describe(mode, stored_value),
        )
        return self._store.read_all()[name]


def _describe(mode: str, value: object) -> str:
    return f"{mode} {value!r}" if mode == ENFORCED else mode


_server: CentralSettings | None = None
_applied: dict[str, Any] | None = None
_server_address: str | None = None


def build_central_settings(
    *,
    config: Mapping[str, object],
    environ: Mapping[str, str],
    store: CentralSettingsStore | None,
    feature_enabled: Callable[[Feature], bool],
) -> CentralSettings:
    """Build this process's server view from its config and environment, and make it current.

    :raises ValueError: a config pin is invalid; the server does not start.
    """
    central = CentralSettings(
        store=store, feature_enabled=feature_enabled, pins=load_pins(config, environ)
    )
    configure_server(central)
    return central


def configure_server(central: CentralSettings | None) -> None:
    """Make *central* this process's server view; ``None`` clears it (tests, host processes)."""
    global _server
    _server = central


def server_view() -> CentralSettings | None:
    """This process's server view, or ``None`` outside the server."""
    return _server


def central_value(
    name: str, environ: Mapping[str, str] | None = None, *, cached: bool = False
) -> Any | None:
    """The enforced value of *name* this process applies, or ``None`` when hosts decide.

    The server reads its own view, with *cached* without reading the database. Elsewhere the
    launch stamp in the environment wins, then the values a host kept from the server.
    """
    if _server is not None:
        return _server.enforced_value(name, cached=cached)
    setting = registry.setting_named(name)
    if setting is None:
        return None
    env = os.environ if environ is None else environ
    raw = env.get(setting.env_var)
    if raw is not None:
        return setting.value_type.from_env(raw)
    return applied_values().get(name)


def applied_values() -> Mapping[str, Any]:
    """The values this host or CLI kept from the server, read from the state file once."""
    global _applied
    if _applied is None:
        own = _server_path()
        # Once servers keep their own files, one without a file has no values: the shared
        # file is then another server's.
        _applied = _read_applied_file(own if own is not None and own.parent.exists() else None)
    return _applied


def apply_host_values(values: Mapping[str, Any]) -> None:
    """Replace the kept values with *values* from the server and persist them."""
    global _applied
    kept = {name: value for name, value in values.items() if _host_delivered(name)}
    _applied = kept
    own = _server_path()
    if own is not None:
        _write_applied_file(kept, own)
    _write_applied_file(kept)


def use_server(server_url: str) -> None:
    """Keep and read the values of the server at *server_url*: a host names its own.

    The first server named on this machine takes the shared file over as its own values.
    """
    global _applied, _server_address
    _server_address, _applied = server_url.rstrip("/"), None
    own = _server_path()
    if own is not None and not own.parent.exists() and _applied_path().exists():
        _write_applied_file(_read_applied_file(), own)


def _host_delivered(name: str) -> bool:
    setting = registry.setting_named(name)
    return setting is not None and setting.host_delivered


def _applied_path() -> Path:
    from omnigent.install_ledger import state_dir

    return state_dir() / APPLIED_FILE_NAME


def _server_path() -> Path | None:
    """This process's server's file; a runner has the address from its host."""
    address = _server_address or os.environ.get("RUNNER_SERVER_URL", "").rstrip("/")
    if not address:
        return None
    name = hashlib.sha256(address.encode("utf-8")).hexdigest()[:16]
    return _applied_path().parent / APPLIED_DIR_NAME / f"{name}.json"


@windows_file_locks.wrap_retry_on_sharing_violation
def _read_applied_text(path: Path) -> str:
    """Read the file, waiting out a writer replacing it on Windows."""
    return path.read_text(encoding="utf-8")


def _read_applied_file(path: Path | None = None) -> dict[str, Any]:
    """Read *path*, or the shared file."""
    path = path or _applied_path()
    try:
        payload = json.loads(_read_applied_text(path))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        _LOGGER.warning("ignoring unreadable central settings file %s", path)
        return {}
    raw = payload.get("settings") if isinstance(payload, dict) else None
    if not isinstance(raw, dict):
        return {}
    kept: dict[str, Any] = {}
    for name, value in raw.items():
        setting = registry.setting_named(name)
        if setting is None or not setting.host_delivered:
            continue
        try:
            kept[name] = setting.normalize(value)
        except ValueError:
            _LOGGER.warning("ignoring invalid kept value for central setting %s", name)
    return kept


def _write_applied_file(values: Mapping[str, Any], path: Path | None = None) -> None:
    """Write *values* to *path*, or to the shared file."""
    path = path or _applied_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        windows_file_locks.write_json_with_retry(
            path,
            {
                "settings": {
                    name: list(v) if isinstance(v, tuple) else v for name, v in values.items()
                }
            },
        )
    except OSError:
        _LOGGER.warning("could not save central settings to %s", path, exc_info=True)
