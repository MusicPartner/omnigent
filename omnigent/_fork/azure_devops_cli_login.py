"""Read the Azure DevOps PAT from ``az devops login`` before other sources (all platforms).

Only while an Azure DevOps Server host is configured. The logic lives in
:mod:`omnigent.runner.azure_devops_cli_login`.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _token(original: Any, module: Any) -> Any:
    from omnigent.runner import azure_devops_cli_login

    return azure_devops_cli_login.wrap_token(original)


register(
    Patch(
        "omnigent.runner.git_providers.azure_devops",
        "_token",
        _token,
        "3b4870f68fd246da",
        "use the PAT az devops login stored, for its organization or allowed hosts only",
    )
)
