"""The server's choice on sending every Copilot CLI tool call to policies.

The server operator decides, not each host. The server reads ``acp_policy.all_tools``
from its config file (default off); the effective value is that key AND the
``acp_policy_all_tools`` release feature. The server sends the value to each host when it
launches a runner, the host stamps it into the runner's environment
(``OMNIGENT_SERVER_ACP_POLICY_ALL_TOOLS``), and the runner uses it instead of its own
``OMNIGENT_FEATURES``. A runner that gets no value (an older server) keeps the host flag.
Standard library only.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping

logger = logging.getLogger(__name__)

STAMP_ENV_VAR = "OMNIGENT_SERVER_ACP_POLICY_ALL_TOOLS"
CONFIG_SECTION = "acp_policy"
CONFIG_KEY = "all_tools"

# Set once by the server process; runners read the stamp from their environment instead.
_server_value: bool | None = None
_logged_source: str | None = None


def config_enabled(config: Mapping[str, object]) -> bool:
    """Read ``acp_policy.all_tools`` from the server config; absent or not a boolean is off."""
    return config_value(config) is True


def config_value(config: Mapping[str, object]) -> bool | None:
    """``acp_policy.all_tools`` when the server config sets it to a boolean, else ``None``."""
    section = config.get(CONFIG_SECTION)
    value = section.get(CONFIG_KEY) if isinstance(section, Mapping) else None
    return value if isinstance(value, bool) else None


def server_launch_value(feature_on: bool, config: Mapping[str, object]) -> bool | None:
    """What the server sends to runners: ``None`` (each host's flag decides, as before) when
    the config does not set the key, else the key AND the release feature."""
    value = config_value(config)
    return None if value is None else feature_on and value


def configure_server(value: bool | None) -> None:
    """Record the server process's effective value; ``None`` clears it."""
    global _server_value
    _server_value = value


def server_value() -> bool | None:
    """The server's effective value, sent to hosts at runner launch; ``None`` if unconfigured."""
    return _server_value


def stamp_value(enabled: bool) -> str:
    """The runner environment form of a value sent by the server."""
    return "1" if enabled else "0"


def stamped_value(environ: Mapping[str, str] | None = None) -> bool | None:
    """The value the server stamped into this runner's environment, or ``None``."""
    env = os.environ if environ is None else environ
    raw = env.get(STAMP_ENV_VAR)
    return {"1": True, "0": False}.get(raw) if raw is not None else None


def resolve(host_flag_on: bool, environ: Mapping[str, str] | None = None) -> bool:
    """Whether every tool call goes to policies: the server's value, else the host flag.

    Logs once at INFO which source decided.
    """
    global _logged_source
    stamped = stamped_value(environ)
    source = "server" if stamped is not None else "host flag"
    value = host_flag_on if stamped is None else stamped
    if _logged_source != source:
        _logged_source = source
        logger.info(
            "copilot policy hook: %s decides (all tool calls to policies: %s)", source, value
        )
    return value
