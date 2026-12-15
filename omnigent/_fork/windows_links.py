"""Links that need no Developer Mode: junctions and hard links where upstream symlinks."""

from __future__ import annotations

import functools
from typing import Any

from omnigent._fork.patches import Patch, register


def _links() -> Any:
    from omnigent.inner import windows_links

    return windows_links


def _kimi_home(original: Any, module: Any) -> Any:
    return _links().before(functools.partial(_links().link_kimi_home, module))(original)


def _pi_resources(original: Any, module: Any) -> Any:
    return _links().before(functools.partial(_links().link_pi_agent_resources, module))(original)


def _pi_mcp_link(original: Any, module: Any) -> Any:  # noqa: ARG001
    return _links().wrap_restore_user_link(original)


def _gemini_tree(original: Any, module: Any) -> Any:  # noqa: ARG001
    return _links().wrap_link_into_isolated_gemini_dir(original)


def _orchestrator_skills(original: Any, module: Any) -> Any:  # noqa: ARG001
    return _links().wrap_orchestrator_skills(original)


for _module, _attr, _factory, _fingerprint, _reason in (
    (
        "omnigent.harnesses.kimi_native.credentials",
        "build_kimi_session_home",
        _kimi_home,
        "9b49db5a14dd4f1d",
        "share the user's Kimi home without symlink rights",
    ),
    (
        "omnigent.inner.pi_settings",
        "_symlink_agent_resources",
        _pi_resources,
        "9d0b4dedde8e814b",
        "share Pi agent resources without symlink rights",
    ),
    (
        "omnigent.inner.pi_mcp",
        "_restore_user_link",
        _pi_mcp_link,
        "3e6d418486abf9c2",
        "relink the user's Pi MCP file without symlink rights",
    ),
    (
        "omnigent.harnesses.antigravity_native.bridge",
        "_link_into_isolated_gemini_dir",
        _gemini_tree,
        "21ef65011cf1b540",
        "junction Gemini skills and extensions without symlink rights",
    ),
    (
        "omnigent.runner.native.orchestration",
        "_ensure_orchestrator_skills_in_bundle",
        _orchestrator_skills,
        "d8407a9340851ae9",
        "junction framework skills into the bundle without symlink rights",
    ),
):
    register(Patch(_module, _attr, _factory, _fingerprint, _reason))
