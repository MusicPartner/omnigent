"""Point literal ``tmux`` argv heads at the host multiplexer through module proxies.

These upstream modules spawn ``tmux`` through ``asyncio.create_subprocess_exec`` or
``subprocess.run``. Their source stays untouched; each module's ``asyncio`` or
``subprocess`` global becomes a proxy that rewrites the program at call time. Harnesses that
``omnigent.native.windows_harness_gate`` refuses on Windows need none, nor do the Claude,
Codex and Copilot mains: only the console attach that ``omnigent.windows_cli_common``
refuses spawns there.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any, Literal

from omnigent._fork.patches import Patch, register

ProxiedLibrary = Literal["asyncio", "subprocess"]

_HARNESSES = "omnigent.harnesses"

MUX_PROXIED_MODULES: tuple[tuple[str, ProxiedLibrary], ...] = (
    *((f"{_HARNESSES}.{name}_native.main", "asyncio") for name in ("pi", "qwen")),
    (f"{_HARNESSES}.qwen_native.bridge", "subprocess"),
    (f"{_HARNESSES}.copilot_native.bridge", "subprocess"),
    (f"{_HARNESSES}.codex_native.process_registry", "subprocess"),
    ("omnigent.repl._tmux_pane", "subprocess"),
    ("omnigent.inner.terminal", "subprocess"),
)


# Harness launch modules whose preflight gates on ``shutil.which("tmux")``; on Windows the
# gate finds the host multiplexer (psmux) instead.
MUX_SHUTIL_MODULES: tuple[str, ...] = tuple(
    f"{_HARNESSES}.{name}_native.main" for name in ("opencode", "pi", "qwen")
)


def _host_mux_is_windows() -> bool:
    from omnigent.native import mux

    return bool(mux._HOST_MUX_IS_WINDOWS)


def _proxied_asyncio(original: Any, module: Any) -> Any:
    from omnigent.native import windows_mux_shim

    return windows_mux_shim.proxy_asyncio(original, _host_mux_is_windows)


def _proxied_subprocess(original: Any, module: Any) -> Any:
    from omnigent.native import windows_mux_shim

    return windows_mux_shim.proxy_subprocess(original, _host_mux_is_windows)


def _proxied_shutil(original: Any, module: Any) -> Any:
    from omnigent.native import windows_mux_shim

    return windows_mux_shim.proxy_shutil(original, _host_mux_is_windows)


_FACTORIES = {"asyncio": _proxied_asyncio, "subprocess": _proxied_subprocess}

for _module, _library in MUX_PROXIED_MODULES:
    register(
        Patch(
            _module,
            _library,
            _FACTORIES[_library],
            None,
            "spawn the host multiplexer for literal tmux argv",
        )
    )

for _module in MUX_SHUTIL_MODULES:
    register(
        Patch(
            _module, "shutil", _proxied_shutil, None, "find the host multiplexer for which(tmux)"
        )
    )
