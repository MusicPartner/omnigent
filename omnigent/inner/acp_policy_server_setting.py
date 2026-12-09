"""The server's choice on sending every Copilot CLI tool call to policies.

The server operator decides, not each host. The server reads ``acp_policy.all_tools``
from its config file; while the server's ``acp_policy_all_tools`` release feature is on,
that key decides. The server sends the value to each host when it launches a runner, the
host stamps it into the runner's environment (``OMNIGENT_SERVER_ACP_POLICY_ALL_TOOLS``),
and the runner uses it instead of its own ``OMNIGENT_FEATURES``. A runner that gets no
value (key unset, server feature off, or an older server) keeps the host flag.
Standard library only.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping

logger = logging.getLogger(__name__)

STAMP_ENV_VAR = "OMNIGENT_SERVER_ACP_POLICY_ALL_TOOLS"
# Host capability: this host stamps the server's value into its runners.
CAP_HOST_SETTING = "acp_policy_all_tools_setting"
CONFIG_SECTION = "acp_policy"
CONFIG_KEY = "all_tools"

# Set once by the server process; runners read the stamp from their environment instead.
_server_value: bool | None = None
_logged_source: str | None = None


def config_value(config: Mapping[str, object]) -> bool | None:
    """``acp_policy.all_tools`` from the server config, ``None`` when absent.

    :raises ValueError: the key is not a boolean, or its section is not a mapping.
    """
    section = config.get(CONFIG_SECTION)
    if section is None:
        return None
    value = section.get(CONFIG_KEY) if isinstance(section, Mapping) else section
    if isinstance(section, Mapping) and (value is None or isinstance(value, bool)):
        return value
    raise ValueError(
        f"{CONFIG_SECTION}.{CONFIG_KEY} in the server config must be true or false, not {value!r}"
    )


def server_launch_value(feature_on: bool, config: Mapping[str, object]) -> bool | None:
    """What the server sends to runners; ``None`` lets each host's flag decide.

    The config key decides only while the release feature is on. A key set while the
    feature is off is ignored with a warning.

    :raises ValueError: the config key is not a boolean.
    """
    value = config_value(config)
    if value is not None and not feature_on:
        logger.warning(
            "%s.%s is set but the server feature %s is off; each host's own flag decides",
            CONFIG_SECTION,
            CONFIG_KEY,
            "acp_policy_all_tools",
        )
        return None
    return value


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
