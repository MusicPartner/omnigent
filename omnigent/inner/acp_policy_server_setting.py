"""The server's choice on sending every Copilot CLI tool call to policies.

The ``acp_policy_all_tools`` central setting decides when an operator enforces it, or pins it
in the server config (``acp_policy.all_tools``). The server sends the enforced value to each
host at runner launch, the host stamps it into the runner's environment
(``OMNIGENT_SERVER_ACP_POLICY_ALL_TOOLS``), and the runner uses it instead of its own
``OMNIGENT_FEATURES``. A runner that gets no value (host decides, feature off, or an older
server) keeps the host flag. Standard library only.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping

from omnigent._fork.central_settings import registry, state

logger = logging.getLogger(__name__)

SETTING_NAME = "acp_policy_all_tools"
STAMP_ENV_VAR = "OMNIGENT_SERVER_ACP_POLICY_ALL_TOOLS"
# Host capability: this host stamps the server's value into its runners.
CAP_HOST_SETTING = registry.CAP_ACP_POLICY_ALL_TOOLS

_logged_source: str | None = None


def stamp_value(enabled: bool) -> str:
    """The runner environment form of a value sent by the server."""
    return "1" if enabled else "0"


def stamped_value(environ: Mapping[str, str] | None = None) -> bool | None:
    """The value the server stamped into this runner's environment, or ``None``."""
    value = state.central_value(SETTING_NAME, environ)
    return value if isinstance(value, bool) else None


def resolve(host_flag_on: bool, environ: Mapping[str, str] | None = None) -> bool:
    """Whether every tool call goes to policies: the server's value, else the host flag.

    Logs once at INFO which source decided.
    """
    global _logged_source
    stamped = stamped_value(environ)
    source = "server" if stamped is not None else "host flag"
    value = registry.effective_value(SETTING_NAME, host_flag_on, stamped)
    if _logged_source != source:
        _logged_source = source
        logger.info(
            "copilot policy hook: %s decides (all tool calls to policies: %s)", source, value
        )
    return value
