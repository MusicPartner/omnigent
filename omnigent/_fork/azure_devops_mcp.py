"""Attribute Azure DevOps pull requests that agents create or change through MCP tools.

Gated by the ``azure_devops_server`` release feature, read on each call. Off, both hooks
answer exactly as upstream does. The leaf is
``omnigent/runner/git_providers/azure_devops_mcp.py``.
"""

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _azure_mcp_prs(original: Any, module: Any) -> Any:  # noqa: ARG001
    from omnigent.runner.git_providers.azure_devops_mcp import wrap_azure_mcp_prs

    return wrap_azure_mcp_prs(original)


def _github_mcp_prs(original: Any, module: Any) -> Any:  # noqa: ARG001
    from omnigent.runner.git_providers.azure_devops_mcp import wrap_github_mcp_prs

    return wrap_github_mcp_prs(original)


register(
    Patch(
        "omnigent.runner.git_providers.azure_devops_observer",
        "mcp_prs",
        _azure_mcp_prs,
        "95cd6a263cb85194",
        "recognize Azure DevOps pull requests in MCP calls by argument and result shape",
    )
)
register(
    Patch(
        "omnigent.runner.git_providers.github_observer",
        "mcp_prs",
        _github_mcp_prs,
        "c01b1803cb35f216",
        "leave Azure DevOps MCP calls with GitHub tool names to the Azure DevOps hook",
    )
)
