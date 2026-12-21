"""Windows guard: the Databricks Copilot gateway and model providers are not supported on Windows.

Both mint their token with a POSIX shell and process group (``sh -c``,
``os.killpg``). Selecting the gateway implicitly falls back to the GitHub route;
requesting it, or a model provider, explicitly fails with a clear message instead
of a shell error, and setup and readiness report a selected provider as unusable.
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


def _refuse_provider(original: Any, module: Any) -> Any:
    from omnigent.inner import copilot_gateway_windows

    return copilot_gateway_windows.wrap_resolve_provider_config(original)


def _no_selected_provider(original: Any, module: Any) -> Any:
    from omnigent.inner import copilot_gateway_windows

    return copilot_gateway_windows.wrap_selected_provider(original)


register(
    Patch(
        "omnigent.inner.copilot_harness",
        "_resolve_provider_config",
        _refuse_provider,
        "fb7b6db7dfe20de3",
        "refuse a Copilot model provider on Windows, which cannot mint its token",
    )
)
register(
    Patch(
        "omnigent.onboarding.copilot_auth",
        "copilot_selected_provider",
        _no_selected_provider,
        "76cff89ea7597550",
        "report a selected Copilot model provider as unusable on Windows",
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
