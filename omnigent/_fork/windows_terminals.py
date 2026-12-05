"""Windows terminal-mux backend routing and psmux orphan reaping."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_REGISTRY = "omnigent.terminals.registry"


def _create_terminal_instance(original: Any, module: Any) -> Any:
    from omnigent.terminals import windows_registry

    return windows_registry.wrap_create_terminal_instance(original)


def _registry_init(original: Any, module: Any) -> Any:
    from omnigent.terminals import windows_registry

    return windows_registry.wrap_init(original)


def _registry_launch(original: Any, module: Any) -> Any:
    from omnigent.terminals import windows_registry

    return windows_registry.wrap_launch(original)


def _reap_orphaned_terminals(original: Any, module: Any) -> Any:
    def reap_orphaned_terminals() -> int:
        """Reap orphaned tmux terminals, plus psmux servers on native Windows.

        :returns: The number of orphaned instance dirs reaped.
        """
        if not module.IS_WINDOWS:
            return original()
        from omnigent.terminals.psmux import (
            reap_orphaned_psmux_terminals,
            reap_orphaned_warm_servers,
        )

        reaped = reap_orphaned_psmux_terminals() + original()
        reap_orphaned_warm_servers()
        return reaped

    return reap_orphaned_terminals


def _write_owner_claim(original: Any, module: Any) -> Any:
    from omnigent.native import windows_owner_claim

    return windows_owner_claim.wrap_write_owner_claim(original)


def _read_owner_claim(original: Any, module: Any) -> Any:
    from omnigent.native import windows_owner_claim

    return windows_owner_claim.wrap_read_owner_claim(original)


def _owner_is_gone(original: Any, module: Any) -> Any:
    from omnigent.native import windows_owner_claim

    return windows_owner_claim.wrap_owner_is_gone(original)


def _tmux_reports_target_gone(original: Any, module: Any) -> Any:
    def tmux_reports_target_gone(detail: str) -> bool:
        """Also recognise psmux's prefixed errors ("psmux: no server running on ...")."""
        if module.IS_WINDOWS:
            detail = detail.removeprefix("psmux: ")
        return original(detail)

    return tmux_reports_target_gone


def _tmux_answered_queries(original: Any, module: Any) -> Any:
    async def tmux_answered_queries(tmux: str, client_env: Any) -> frozenset[str] | None:
        """Skip the probe on Windows: its pane runs /bin/sh, stty and cat, so it only times out.

        ``None`` is upstream's own fallback: the browser answers every query, as before.
        """
        from omnigent._platform import IS_WINDOWS

        if IS_WINDOWS:
            return None
        return await original(tmux, client_env)

    return tmux_answered_queries


register(
    Patch(
        _REGISTRY,
        "create_terminal_instance",
        _create_terminal_instance,
        "138432edccd296df",
        "dispatch terminal creation to the mux backend of the launching registry",
    )
)
register(
    Patch(
        _REGISTRY,
        "TerminalRegistry.__init__",
        _registry_init,
        "80aff2a5a910a29b",
        "add the backend option",
    )
)
register(
    Patch(
        _REGISTRY,
        "TerminalRegistry.launch",
        _registry_launch,
        "12f85e3736b4a43a",
        "scope the mux backend to one launch",
    )
)
register(
    Patch(
        "omnigent.inner.terminal",
        "reap_orphaned_terminals",
        _reap_orphaned_terminals,
        "7cbdf2273907fdd1",
        "also reap orphaned psmux servers on Windows",
    )
)
register(
    Patch(
        "omnigent.inner.terminal",
        "_tmux_reports_target_gone",
        _tmux_reports_target_gone,
        "173ef70a134d3d79",
        "treat a dead psmux server as gone instead of probing it forever",
    )
)
register(
    Patch(
        "omnigent.terminals.query_replies",
        "tmux_answered_queries",
        _tmux_answered_queries,
        "747c665379b2d445",
        "skip the POSIX-shell query-reply probe that delays each first psmux attach by 2-3 s",
    )
)
for _attr, _factory, _fingerprint in (
    ("write_owner_claim", _write_owner_claim, "ca669e852041668c"),
    ("read_owner_claim", _read_owner_claim, "d33b6012cf024589"),
    ("owner_is_gone", _owner_is_gone, "0049b376cc15ee3a"),
):
    register(
        Patch(
            "omnigent.native.owner_claim",
            _attr,
            _factory,
            _fingerprint,
            "record the owner's creation time so a reused Windows PID is not taken for the owner",
        )
    )
