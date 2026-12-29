"""The server's choice on sending every Copilot CLI tool call to policies.

The ``acp_policy_all_tools`` central setting decides when an operator enforces it, or pins it
in the server config (``acp_policy.all_tools``). The server sends the enforced value to each
host at runner launch, the host stamps it into the runner's environment
(``OMNIGENT_SERVER_ACP_POLICY_ALL_TOOLS``). A runner that gets no value has it off.
Standard library only.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnigent._fork.central_settings import state

SETTING_NAME = "acp_policy_all_tools"
STAMP_ENV_VAR = "OMNIGENT_SERVER_ACP_POLICY_ALL_TOOLS"
# Host capability: this host stamps the server's value into its runners.
CAP_HOST_SETTING = "acp_policy_all_tools_setting"


def stamped_value(environ: Mapping[str, str] | None = None) -> bool | None:
    """The value the server stamped into this runner's environment, or ``None``."""
    value = state.central_value(SETTING_NAME, environ)
    return value if isinstance(value, bool) else None
