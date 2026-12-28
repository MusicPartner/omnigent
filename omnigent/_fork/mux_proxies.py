"""Point literal ``tmux`` argv heads at the host multiplexer through module proxies.

These upstream modules spawn ``tmux`` through ``asyncio.create_subprocess_exec`` or
``subprocess.run``. Their source stays untouched; each module's ``asyncio`` or
``subprocess`` global becomes a proxy that rewrites the program at call time. Harnesses that
``omnigent.native.windows_harness_gate`` refuses on Windows need none.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any, Literal

from omnigent._fork.patches import Patch, register

ProxiedLibrary = Literal["asyncio", "subprocess"]

_HARNESSES = "omnigent.harnesses"

# Harnesses whose command attaches this console: their check for a local terminal.
_ATTACH_CHECKS = {
    "claude": ("_can_attach_direct_tmux", "004fe02aa3eedd9d"),
    "codex": ("_direct_tmux_unavailable_reason", "94de5b580b5416a4"),
    "copilot": ("_direct_tmux_unavailable_reason", "83df2003ba398712"),
    "pi": ("_direct_tmux_unavailable_reason", "ab6ea1cdcbe6fcf5"),
    "qwen": ("_direct_tmux_unavailable_reason", "b049d985e862eaa7"),
}

MUX_PROXIED_MODULES: tuple[tuple[str, ProxiedLibrary], ...] = (
    *((f"{_HARNESSES}.{name}_native.main", "asyncio") for name in _ATTACH_CHECKS),
    (f"{_HARNESSES}.qwen_native.bridge", "subprocess"),
    (f"{_HARNESSES}.copilot_native.bridge", "subprocess"),
    (f"{_HARNESSES}.codex_native.process_registry", "subprocess"),
    ("omnigent.repl._tmux_pane", "subprocess"),
    ("omnigent.inner.terminal", "subprocess"),
)


# Harness launch modules whose preflight gates on ``shutil.which("tmux")``; on Windows the
# gate finds the host multiplexer (psmux) instead.
MUX_SHUTIL_MODULES: tuple[str, ...] = tuple(
    f"{_HARNESSES}.{name}_native.main" for name in ("opencode", *_ATTACH_CHECKS)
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


def _attach_check(original: Any, module: Any) -> Any:
    from omnigent.native import windows_mux_shim

    return windows_mux_shim.wrap_attach_check(original, _host_mux_is_windows)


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

for _name, (_attr, _fingerprint) in _ATTACH_CHECKS.items():
    register(
        Patch(
            f"{_HARNESSES}.{_name}_native.main",
            _attr,
            _attach_check,
            _fingerprint,
            "attach this console to a psmux terminal, which has no socket file",
        )
    )

for _module in MUX_SHUTIL_MODULES:
    register(
        Patch(
            _module, "shutil", _proxied_shutil, None, "find the host multiplexer for which(tmux)"
        )
    )
