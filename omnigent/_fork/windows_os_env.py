"""OS environment, filesystem, local tool and content search wrappers."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_OS_ENV = "omnigent.inner.os_env"
_FILESYSTEM = "omnigent.runner.environment_filesystem"
_UPLOAD_FILE = "omnigent.tools.builtins.upload_file"
_SEARCH = "omnigent.runner.content_search"
_SEARCH_SOURCE = "omnigent.workspace_content_search"
_LOCAL = "omnigent.tools.local"


def _shell_tool_description(original: Any, module: Any) -> Any:
    from omnigent.tools.builtins.windows_shell_tool import wrap_description

    return wrap_description(original)


def _watch_tool_description(original: Any, module: Any) -> Any:
    from omnigent.tools.builtins.windows_shell_tool import wrap_watch_description

    return wrap_watch_description(original)


def _powershell_post_init(original: Any, module: Any) -> Any:
    from omnigent.inner.windows_os_shell import wrap_post_init

    return wrap_post_init(original)


def _powershell_argv(original: Any, module: Any) -> Any:
    from omnigent.inner.windows_os_shell import wrap_shell_argv

    return wrap_shell_argv(original)


def _no_posix_shell_lookup(original: Any, module: Any) -> Any:
    from omnigent.native.windows_mux_shim import _ModuleProxy

    def which(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        import shutil

        # Agent-authored commands use native Windows syntax, so a Git-for-Windows
        # bash on PATH must not take over: the helper falls back to COMSPEC.
        if module.IS_WINDOWS and cmd in ("bash", "sh"):
            return None
        return shutil.which(cmd, *args, **kwargs)

    return _ModuleProxy(original, {"which": which})


def _abstract_launch(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_os_launch

    return windows_os_launch.unsupported_launch_command


def _caller_launch(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_os_launch

    return windows_os_launch.caller_process_launch_command(module)


def _launch_operation(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_os_launch

    return windows_os_launch.wrap_helper_request(original)


def _python_probe(original: Any, module: Any) -> Any:
    from omnigent.runner import windows_filesystem

    return windows_filesystem.run_python_probe(module)


def _is_absolute(original: Any, module: Any) -> Any:
    from omnigent.runner import windows_filesystem

    return windows_filesystem.wrap_is_absolute_request(original)


def _confined_target(original: Any, module: Any) -> Any:
    from omnigent.runner import windows_filesystem

    return windows_filesystem.wrap_target(original, module)


def _confined_stat(original: Any, module: Any) -> Any:
    from omnigent.runner import windows_filesystem

    return windows_filesystem.wrap_stat(original, module)


def _validate_relative(original: Any, module: Any) -> Any:
    # The host workspace validator's rule: refuse a drive, share or root, then use '/'.
    from omnigent._fork.windows_path_fixes import _workspace_relative_path

    return _workspace_relative_path(original, module)


def _search_script(original: Any, module: Any) -> Any:
    from omnigent.runner import windows_content_search

    return windows_content_search.search_script(original)


def _script_command(original: Any, module: Any) -> Any:
    from omnigent.runner import python_probe

    return python_probe.wrap_script_command(original)


def _run_os_env(original: Any, module: Any) -> Any:
    from omnigent.runner import windows_filesystem

    return windows_filesystem.wrap_run_os_env_async(original)


def _search_content(original: Any, module: Any) -> Any:
    from omnigent.runner import windows_content_search

    return windows_content_search.wrap_search_content(original)


def _delete_beneath(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_os_delete

    return windows_os_delete.wrap_delete_beneath(original)


def _environment_delete(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_os_delete

    return windows_os_delete.wrap_environment_delete(original)


def _read_regular_file_beneath(original: Any, module: Any) -> Any:
    from omnigent.runner import windows_filesystem

    return windows_filesystem.wrap_read_regular_file_beneath(original)


def _safe_open(original: Any, module: Any) -> Any:
    from omnigent.tools.builtins import windows_upload_file

    return windows_upload_file.wrap_safe_open(original)


def _stdout_response(original: Any, module: Any) -> Any:
    from omnigent.tools import windows_local

    return windows_local.wrap_read_stdout_response(original, module)


register(
    Patch(
        _OS_ENV,
        "OSEnvironment.launch_command",
        _abstract_launch,
        None,
        "declare argv launches, which avoid Windows shell quoting",
        create=True,
    )
)
register(
    Patch(
        _OS_ENV,
        "CallerProcessOSEnvironment.launch_command",
        _caller_launch,
        None,
        "run argv through the sandboxed helper",
        create=True,
    )
)
register(
    Patch(
        _OS_ENV,
        "_handle_helper_request",
        _launch_operation,
        "6bd5c95f9247fe5b",
        "run a launch request's argv with the shell operation's limits, without the shell",
    )
)
register(
    Patch(
        _FILESYSTEM,
        "CallerProcessFilesystem._run_python_probe",
        _python_probe,
        None,
        "run filesystem probes by argv on Windows",
        create=True,
    )
)
register(
    Patch(
        _FILESYSTEM,
        "is_absolute_request",
        _is_absolute,
        "065fbd93397e8e7c",
        "accept full Windows drive and UNC share paths, not C:name, \\x or device paths",
    )
)
register(
    Patch(
        _FILESYSTEM,
        "_validate_path",
        _validate_relative,
        "a179a3c2101f6225",
        "refuse Windows drive, share and root paths and use '/', as the host workspace does",
    )
)
register(
    Patch(
        _FILESYSTEM,
        "_python_script_command",
        _script_command,
        "e102cc4ea0758339",
        "remember the script so a local Windows probe can run by argv",
    )
)
register(
    Patch(
        _FILESYSTEM,
        "_run_os_env_async",
        _run_os_env,
        "c0a5676fbcb69f87",
        "run marked filesystem probes by argv on Windows",
    )
)
register(
    Patch(
        _SEARCH_SOURCE,
        "_SEARCH_SCRIPT",
        _search_script,
        None,
        "emit forward-slash paths and ASCII JSON on Windows",
    )
)
# content_search imports the helper by name, so its copy needs the wrapper too.
register(
    Patch(
        _SEARCH,
        "_python_script_command",
        _script_command,
        "e102cc4ea0758339",
        "mark the content-search script command for an argv run on Windows",
    )
)
register(
    Patch(
        _SEARCH,
        "search_content",
        _search_content,
        "048f6ad032e464be",
        "search a local Windows workspace by argv instead of a shell",
    )
)
register(
    Patch(
        _LOCAL,
        "_read_stdout_response",
        _stdout_response,
        "f23a2302f11148fa",
        "enforce the logical response limit on the stdout protocol",
    )
)
register(
    Patch(
        "omnigent.tools.builtins.os_env",
        "SysOsShellTool.description",
        _shell_tool_description,
        "dfe6c1941add0e04",
        "say that sys_os_shell runs cmd.exe on Windows",
    )
)
register(
    Patch(
        "omnigent.tools.builtins.watch",
        "SysWatchSetTool.description",
        _watch_tool_description,
        "339074abab7e21c9",
        "say that a watch check runs cmd.exe on Windows",
    )
)
register(
    Patch(
        _OS_ENV,
        "CallerProcessOSEnvironment.__post_init__",
        _powershell_post_init,
        "a2dfb570a4b78cc4",
        "run the built-in OS shell in PowerShell on Windows",
    )
)
register(
    Patch(
        _OS_ENV,
        "shutil",
        _no_posix_shell_lookup,
        None,
        "keep the OS helper's shell cmd.exe on Windows even with bash on PATH",
    )
)
register(
    Patch(
        _OS_ENV,
        "_shell_argv",
        _powershell_argv,
        "9fb7cd720a298277",
        "run PowerShell without a profile or prompts, with plain-text errors",
    )
)
register(
    Patch(
        _OS_ENV,
        "_delete_beneath",
        _delete_beneath,
        "fae037731bd8dc06",
        "delete through held no-follow handles; Windows lacks dir_fd",
    )
)
register(
    Patch(
        _FILESYSTEM,
        "CallerProcessFilesystem.delete",
        _environment_delete,
        "78dc30ad04c30434",
        "delete a full Windows path inside the workspace without rm, which PowerShell lacks",
    )
)
register(
    Patch(
        _FILESYSTEM,
        "read_regular_file_beneath",
        _read_regular_file_beneath,
        "7a4ad9edf28bf0fc",
        "read through held no-follow handles; Windows lacks dir_fd",
    )
)
register(
    Patch(
        _FILESYSTEM,
        "CallerProcessFilesystem._target",
        _confined_target,
        "afd3a1c84dd95c3b",
        "list and search a relative path at its location inside the root, refusing a junction out",
    )
)
register(
    Patch(
        _FILESYSTEM,
        "CallerProcessFilesystem.stat",
        _confined_stat,
        "aa8d49b114c9e459",
        "refuse to stat a relative path whose location escapes the root through a junction",
    )
)
register(
    Patch(
        _UPLOAD_FILE,
        "safe_open",
        _safe_open,
        "ae2d82550baafba7",
        "open uploads through held no-follow handles; Windows lacks dir_fd",
    )
)
