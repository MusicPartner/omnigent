"""Windows support for the Copilot model provider; the Databricks gateway stays unsupported.

The provider's token command runs without ``sh`` and ``os.killpg`` (a static key needs
no process). The Databricks gateway token is a POSIX shell pipeline: selecting the
gateway implicitly falls back to the GitHub route, and requesting it explicitly fails
with a clear message instead of a shell error.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _refuse_gateway(original: Any, module: Any) -> Any:
    from omnigent.inner import copilot_gateway_windows

    return copilot_gateway_windows.wrap_resolve_gateway_config(original)


def _no_default_provider(original: Any, module: Any) -> Any:
    from omnigent.inner import copilot_gateway_windows

    return copilot_gateway_windows.wrap_default_provider(original)


def _mint_token(original: Any, module: Any) -> Any:
    from omnigent.inner import copilot_gateway_windows

    return copilot_gateway_windows.wrap_mint_gateway_token(module, original)


register(
    Patch(
        "omnigent.inner.copilot_executor",
        "_mint_gateway_token",
        _mint_token,
        "baa20fc8fcf0a0a6",
        "mint the Copilot provider bearer without sh/killpg on Windows",
    )
)
register(
    Patch(
        "omnigent.inner.copilot_harness",
        "_resolve_gateway_config",
        _refuse_gateway,
        "0e2cb1a6f62ff22f",
        "refuse the Databricks Copilot gateway on Windows, which cannot mint its token",
    )
)
register(
    Patch(
        "omnigent.onboarding.copilot_auth",
        "copilot_databricks_provider_for_default_model",
        _no_default_provider,
        "ec176f6ee47589bd",
        "keep Copilot on the GitHub route on Windows instead of the Databricks gateway",
    )
)
