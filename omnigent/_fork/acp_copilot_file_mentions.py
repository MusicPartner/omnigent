"""Copilot CLI ACP agents open ``@``-mentioned workspace files without a config opt-in (fork).

Upstream defaults ``workspace_file_mentions`` to off for every configured ACP agent.
Copilot CLI (``copilot --acp``) reads an ``[Attached: <path>]`` marker sent as prompt
text with its own file view tool, so the fork turns the flag on for it. An explicit
``workspace_file_mentions`` value in the agent's config still wins.
"""

from __future__ import annotations


def default_workspace_file_mentions(command: str) -> bool:
    """Return whether an ACP agent launched by *command* opts in to file mentions by default.

    :param command: The configured launch command, e.g. ``"copilot --acp"``.
    :returns: ``True`` for the Copilot CLI, ``False`` for every other agent.
    """
    from omnigent.inner.acp_copilot_policy_hook import is_copilot_command

    return is_copilot_command(command)
