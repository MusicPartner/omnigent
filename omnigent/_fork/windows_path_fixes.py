"""Wrappers for Windows path handling in workspace validation, logs, temp dirs and shells."""

# ruff: noqa: ARG001

from __future__ import annotations

import sys
from typing import Any

from omnigent._fork.patches import Patch, passthrough, register, replaces_upstream

_HOST_WORKSPACE_PATH_REASON = "name host workspace paths with '/' separators on Windows"
_HOST_WORKSPACE_LINK_REASON = "refuse junctions in host workspace paths as POSIX refuses symlinks"
_BRIDGE_TMPDIR_REASON = "default the MCP relay TMPDIR to the Windows temp dir, not /tmp"


def _fixes() -> Any:
    from omnigent import windows_path_fixes

    return windows_path_fixes


def _validate_workspace(original: Any, module: Any) -> Any:
    return _fixes().wrap_validate_workspace(original)


def _process_log_path(original: Any, module: Any) -> Any:
    return _fixes().wrap_create_process_log_path(original)


def _bridge_tmpdir(original: Any, module: Any) -> Any:
    return _fixes().wrap_windows_tmpdir(original)


def _server_configuration(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)
    return _fixes().wrap_server_configuration(original)


def _build_wheels(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)
    return _fixes().wrap_build_wheels(original, module)


def _bedrock_shell(original: Any, module: Any) -> Any:
    return _fixes().wrap_bedrock_auth_shell(original, module)


@replaces_upstream
def _model_listing_shell(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)
    return _fixes().wrap_model_listing_shell(original)


def _latest_cli_link(original: Any, module: Any) -> Any:
    return _fixes().wrap_update_latest_link(original)


def _native_worktree_root(original: Any, module: Any) -> Any:
    return _fixes().wrap_native_worktree_root(original)


def _native_worktree_list(original: Any, module: Any) -> Any:
    return _fixes().wrap_native_worktree_list(original)


def _agent_cache_root(original: Any, module: Any) -> Any:
    from omnigent import windows_resolve

    return windows_resolve.wrap_resolve_cache_root(original)


@replaces_upstream
def _published_location(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)
    from omnigent import windows_resolve

    return windows_resolve.wrap_published_location(original, module)


@replaces_upstream
def _agent_cache_path(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)
    from omnigent import windows_resolve

    return windows_resolve.wrap_cache_path(original)


def _agent_cache_extract(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)
    from omnigent import windows_resolve

    return windows_resolve.wrap_extract_and_cache(original)


@replaces_upstream
def _space_resolve(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)
    from omnigent import windows_resolve

    return windows_resolve.wrap_space_resolve(original, module)


def _space_delete_tree(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)
    from omnigent import windows_resolve

    return windows_resolve.wrap_space_delete_tree(original, module)


def _list_owned_page(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)
    from omnigent import windows_resolve

    return windows_resolve.wrap_list_owned_page(original, module)


@replaces_upstream
def _drain_trash(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)
    from omnigent import windows_resolve

    return windows_resolve.wrap_drain_trash(original, module)


def _workspace_relative_path(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)
    return _fixes().wrap_workspace_relative_path(original)


@replaces_upstream
def _workspace_lstat_beneath(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)
    from omnigent import windows_workspace_links

    return windows_workspace_links.wrap_lstat_beneath(original)


@replaces_upstream
def _listed_lstat_beneath(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)
    from omnigent import windows_workspace_links

    return windows_workspace_links.wrap_listed_lstat_beneath(original)


def _git_fixed_configuration(original: Any, module: Any) -> Any:
    return _fixes().git_fixed_configuration(original)


def _clone_hooks_path(original: Any, module: Any) -> Any:
    return _fixes().wrap_git_clone_hooks_path(original, module)


def _skill_resource_paths(original: Any, module: Any) -> Any:
    return _fixes().wrap_skill_resource_paths(original)


def _spa_static_get_response(original: Any, module: Any) -> Any:
    return _fixes().wrap_spa_static_get_response(original)


_PATCHES = [
    (
        "omnigent.runtime.agent_cache",
        "AgentCache._resolve_cache_root",
        _agent_cache_root,
        "3a4a1b8648c1b8fb",
        "keep a racing \\\\?\\ prefix off the memoized agent cache root",
    ),
    (
        "omnigent.runtime.agent_cache",
        "_published_location",
        _published_location,
        "df6405b8ab7cb5c9",
        "read the location marker relative to its cache directory handle",
    ),
    (
        "omnigent.runtime.agent_cache",
        "AgentCache._cache_path",
        _agent_cache_path,
        "885abbb3a9296b35",
        "accept the \\\\?\\ spelling of an agent's own cache path, still refusing a redirect",
    ),
    (
        "omnigent.runtime.agent_cache",
        "AgentCache._extract_and_cache",
        _agent_cache_extract,
        "4f77b67c5d90f7b4",
        "publish an extracted agent once no scanner has one of its files open",
    ),
    (
        "omnigent.stores.space_store.local",
        "LocalSpaceFiles._resolve",
        _space_resolve,
        "f0a637aeaf0abbe1",
        "refuse names Windows gives another meaning; accept a racing \\\\?\\ prefix in the scope",
    ),
    (
        "omnigent.stores.space_store.local",
        "LocalSpaceFiles.delete_tree",
        _space_delete_tree,
        "589145f196ddeabf",
        "delete a junction inside the scope itself, not the folder it leads to",
    ),
    (
        "omnigent.stores.space_store.local",
        "LocalSpaceStore.list_owned_page",
        _list_owned_page,
        "26e4d1ee39a4ad11",
        "one space replaced by a junction does not fail its owner's whole page",
    ),
    (
        "omnigent.stores.space_store.local",
        "_drain_trash",
        _drain_trash,
        "b259cf4df395993f",
        "empty the trash without following a folder swapped for a link",
    ),
    (
        "omnigent.server.app",
        "_SPAStaticFiles.get_response",
        _spa_static_get_response,
        "a32a794377e3c317",
        "give the web UI mount URL-style paths so unknown API routes 404 and assets cache",
    ),
    (
        "omnigent.server.routes._workspace_validation",
        "validate_workspace",
        _validate_workspace,
        "a2ed715ad5bab646",
        "reject a workspace path too long for CreateProcess before the session is created",
    ),
    (
        "omnigent.process_logging",
        "create_process_log_path",
        _process_log_path,
        "3deef00cc5fa3b97",
        "keep ':' out of log file names, where it opens an NTFS data stream",
    ),
    (
        "omnigent.harnesses.antigravity_native.bridge",
        "build_mcp_config",
        _bridge_tmpdir,
        "a2f78641b3104e62",
        _BRIDGE_TMPDIR_REASON,
    ),
    (
        "omnigent.harnesses.cursor_native.bridge",
        "build_mcp_config",
        _bridge_tmpdir,
        "fcc1ce016cd95bb4",
        _BRIDGE_TMPDIR_REASON,
    ),
    (
        "omnigent.harnesses.devin_native.bridge",
        "build_devin_mcp_server",
        _bridge_tmpdir,
        "378451815e11c24e",
        _BRIDGE_TMPDIR_REASON,
    ),
    (
        "omnigent.harnesses.kiro_native.bridge",
        "build_kiro_mcp_config",
        _bridge_tmpdir,
        "41ab4465a2dc3c28",
        _BRIDGE_TMPDIR_REASON,
    ),
    (
        "omnigent.harnesses.qwen_native.bridge",
        "build_mcp_server_entry",
        _bridge_tmpdir,
        "f48b43d2160538e0",
        _BRIDGE_TMPDIR_REASON,
    ),
    (
        "omnigent.harnesses.claude_native.main",
        "_bedrock_config_for_native_claude",
        _bedrock_shell,
        "ae363fee7e310a0f",
        "run a Bedrock auth_command through the Windows shell, not /bin/sh",
    ),
    (
        "omnigent.models.model_catalog",
        "default_shell_argv",
        _model_listing_shell,
        "86f9adf1110c66ab",
        "keep the quotes of a provider auth_command that lists models",
    ),
    (
        "omnigent.cli_diagnostics",
        "_update_latest_symlink",
        _latest_cli_link,
        "aab57bcbc78190d2",
        "hard-link latest-cli.log when symlinks are not allowed",
    ),
    (
        "omnigent.host.workspace_git.runner",
        "_FIXED_CONFIGURATION",
        _git_fixed_configuration,
        None,
        "use the platform null device for core.hooksPath, not a drive-relative dev/null",
    ),
    (
        "omnigent.cli",
        "_resolve_server_configuration",
        _server_configuration,
        "03ca6d4a72805cdc",
        "open the drive path a Git Bash SQLite address names, not a new folder at the drive root",
    ),
    (
        "omnigent.onboarding.sandboxes.bootstrap",
        "build_wheels",
        _build_wheels,
        "8068c146318b0a4b",
        "default the wheel tarball and build log to the Windows temp dir, not /tmp",
    ),
    (
        "omnigent.cli",
        "_clone_github_source",
        _clone_hooks_path,
        "7f6d84effadfd43c",
        "use the platform null device for the clone's core.hooksPath",
    ),
    (
        "omnigent.tools.builtins.load_skill",
        "list_skill_resources",
        _skill_resource_paths,
        "9733eefd73e9a452",
        "list skill resources with '/' separators on Windows, as read_skill_file documents",
    ),
    (
        "omnigent.workspace_fs",
        "_validate_path",
        _workspace_relative_path,
        "a179a3c2101f6225",
        _HOST_WORKSPACE_PATH_REASON,
    ),
    (
        "omnigent.host.workspace_search",
        "_validate_path",
        _workspace_relative_path,
        "a179a3c2101f6225",
        _HOST_WORKSPACE_PATH_REASON,
    ),
    (
        "omnigent.host.workspace_text_priority",
        "_validate_path",
        _workspace_relative_path,
        "a179a3c2101f6225",
        _HOST_WORKSPACE_PATH_REASON,
    ),
    (
        "omnigent.host.workspace_git.working_copy",
        "_validate_path",
        _workspace_relative_path,
        "a179a3c2101f6225",
        _HOST_WORKSPACE_PATH_REASON,
    ),
    (
        "omnigent.runner.environment_filesystem",
        "lstat_beneath",
        _workspace_lstat_beneath,
        "96c8e7d0d493d3cf",
        _HOST_WORKSPACE_LINK_REASON,
    ),
    (
        "omnigent.host.workspace_search",
        "lstat_beneath",
        _workspace_lstat_beneath,
        "96c8e7d0d493d3cf",
        _HOST_WORKSPACE_LINK_REASON,
    ),
    (
        "omnigent.host.workspace_text_priority",
        "lstat_beneath",
        _workspace_lstat_beneath,
        "96c8e7d0d493d3cf",
        _HOST_WORKSPACE_LINK_REASON,
    ),
    (
        "omnigent.host.workspace_git.working_copy",
        "lstat_beneath",
        _listed_lstat_beneath,
        "96c8e7d0d493d3cf",
        "refuse junctions, and list changes on ReFS drives, whose file ids exceed 64 bits",
    ),
    (
        "omnigent.host.workspace_git.snapshot_capture",
        "lstat_beneath",
        _workspace_lstat_beneath,
        "96c8e7d0d493d3cf",
        _HOST_WORKSPACE_LINK_REASON,
    ),
    (
        "omnigent.host.git_worktree",
        "_main_work_tree",
        _native_worktree_root,
        "49af18f203ca8a9b",
        "report the main work tree with native separators like created worktrees",
    ),
    (
        "omnigent.host.git_worktree",
        "list_worktrees",
        _native_worktree_list,
        "48b1681801e52d70",
        "list worktree paths with native separators like created worktrees",
    ),
]

for _module, _attr, _factory, _fingerprint, _reason in _PATCHES:
    register(Patch(_module, _attr, _factory, _fingerprint, _reason))
