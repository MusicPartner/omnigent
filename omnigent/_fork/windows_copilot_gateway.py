"""Windows guard: the Databricks Copilot gateway is not supported on Windows.

The gateway mints its token with a POSIX shell and process group (``sh -c``,
``os.killpg``). Selecting it implicitly falls back to the GitHub route, and
requesting it explicitly fails with a clear message instead of a shell error.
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
        "afca2cf75df1a766",
        "keep Copilot on the GitHub route on Windows instead of the Databricks gateway",
    )
)
