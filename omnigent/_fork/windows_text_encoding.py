"""Wrappers that keep UTF-8, cp1252 and OEM-code-page text intact."""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
import sys
from collections.abc import Mapping
from typing import Any

from omnigent._fork.patches import Patch, passthrough, register, replaces_upstream

_OS_ENV = "omnigent.inner.os_env"
_PROC = "omnigent.inner._proc"
_WORKSPACE_FS = "omnigent.workspace_fs"
_REGISTRY = "omnigent.runtime.filesystem_registry"
_WORKING_COPY = "omnigent.host.workspace_git.working_copy"
_CODING = "omnigent.client_tools.coding"


@replaces_upstream
def _exec_git(original: Any, module: Any) -> Any:
    from omnigent import windows_text_encoding
    from omnigent.host import windows_worktree_create

    def exec_git(
        args: list[str], *, cwd: str, timeout: float, extra_env: Mapping[str, str] | None = None
    ) -> Any:
        return windows_text_encoding.git_text_run(
            windows_worktree_create.checkout_args(args), cwd, timeout, extra_env
        )

    return exec_git


def _os_text_replacement(maker_name: str) -> Any:
    @replaces_upstream
    def factory(original: Any, module: Any) -> Any:
        if sys.platform != "win32":
            return passthrough(original)
        from omnigent.inner import windows_os_text

        return getattr(windows_os_text, maker_name)(module)

    return factory


def _console_run_isolated(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)
    from omnigent.inner import windows_os_text

    return windows_os_text.wrap_run_isolated(original)


def _cap_file_bytes(original: Any, module: Any) -> Any:
    from omnigent import windows_workspace_text

    return windows_workspace_text.wrap_cap_file_bytes(original)


def _reader_diff(original: Any, module: Any) -> Any:
    from omnigent import windows_workspace_text
    from omnigent.workspace_runner_required import wrap_runner_required

    return windows_workspace_text.wrap_diff(wrap_runner_required(original, module), module)


def _reader_changes(original: Any, module: Any) -> Any:
    from omnigent.workspace_runner_required import wrap_runner_required

    return wrap_runner_required(original, module)


def _repository_reader(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def _reader(self: Any, root: Any) -> Any:
        if self._run_repository_git is not None:
            return original(self, root)
        # Deferred here and below: it subclasses an error of the module being patched.
        from omnigent.workspace_runner_required import RunnerRequired

        try:
            return original(self, root)
        except module.GitStatusUnavailable as exc:
            raise RunnerRequired(exc.reason) from None

    return _reader


def _repository_changes(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def list_changed_files(self: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return original(self, *args, **kwargs)
        except module.GitStatusUnavailable as exc:
            from omnigent.workspace_runner_required import RunnerRequired

            # Upstream reports a repository's failure as one of that repository alone.
            if isinstance(exc.__cause__, RunnerRequired):
                raise exc.__cause__ from None
            raise

    return list_changed_files


def _git_baseline(original: Any, module: Any) -> Any:
    from omnigent import windows_workspace_text

    return windows_workspace_text.wrap_get_baseline(original, module)


def _read_base_file(original: Any, module: Any) -> Any:
    from omnigent import windows_workspace_text

    return windows_workspace_text.wrap_read_base_file(original, module)


def _inline_text_file_data(original: Any, module: Any) -> Any:
    from omnigent.windows_text import labelled_as_text, utf8_text_data_uri

    @functools.wraps(original)
    def inline_text_file_data(file_data: object) -> str:
        return original(utf8_text_data_uri(labelled_as_text(file_data)))

    return inline_text_file_data


def _to_codex_input_items(original: Any, module: Any) -> Any:
    from omnigent.windows_text import labelled_as_text, utf8_text_data_uri

    def items_of(block: dict[str, Any]) -> list[dict[str, Any]]:
        if block.get("type") != "input_file" or "file_data" not in block:
            return original([block])
        data = utf8_text_data_uri(labelled_as_text(block["file_data"]))
        items = original([{**block, "file_data": data}])
        if not items and block.get("filename") and str(data).partition(",")[2]:
            from omnigent.inner.native_attachments import unresolved_attachment_marker

            # Codex takes only text and images: the model must know that a file is missing.
            items = [{"type": "text", "text": unresolved_attachment_marker(block)}]
        return items

    @functools.wraps(original)
    def to_codex_input_items(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [item for items in _within_the_limit(blocks, items_of) for item in items]

    return to_codex_input_items


def _within_the_limit(blocks: list[dict[str, Any]], items_of: Any) -> list[list[dict[str, Any]]]:
    """The items of each block, without the largest files if Codex would refuse the whole turn."""
    from omnigent.inner.codex_native_executor import _MAX_CODEX_TEXT_INPUT_CHARS as limit
    from omnigent.inner.native_attachments import unresolved_attachment_marker

    def size(items: list[dict[str, Any]]) -> int:
        return sum(len(item.get("text", "")) for item in items)

    parts = [items_of(block) for block in blocks]
    files = [index for index, block in enumerate(blocks) if block.get("type") == "input_file"]
    for index in sorted(files, key=lambda index: size(parts[index]), reverse=True):
        if sum(map(size, parts)) <= limit:
            break
        name = blocks[index].get("filename") or "attachment"
        reason = f"{name} (Codex takes at most {limit} characters in one message)"
        marker = unresolved_attachment_marker({"filename": reason})
        parts[index] = [{"type": "text", "text": marker}]
    return parts


def _coding_path(original: Any, module: Any) -> Any:
    from omnigent.client_tools import windows_text_path

    return windows_text_path.text_path_class(original)


_OS_TEXT_PATCHES = (
    (
        "_is_binary_file",
        "32bd2aecd56bf363",
        "make_is_binary_file",
        "classify cp1252 text as text, not binary",
    ),
    (
        "_read_impl",
        "c898856e9fc3a0ee",
        "make_read_impl",
        "return cp1252 files as text and strip a UTF-8 BOM",
    ),
    (
        "_write_impl",
        "bf4bf6dd53178972",
        "make_write_impl",
        "keep the file's encoding, BOM and line endings; write LF as LF",
    ),
    (
        "_edit_impl",
        "7735981986eee0fe",
        "make_edit_impl",
        "edit without turning cp1252 bytes into U+FFFD or changing line endings",
    ),
)
for _attr, _fingerprint, _maker, _reason in _OS_TEXT_PATCHES:
    register(Patch(_OS_ENV, _attr, _os_text_replacement(_maker), _fingerprint, _reason))
register(
    Patch(
        _PROC,
        "run_isolated",
        _console_run_isolated,
        "dff18932b97cbbf1",
        "decode shell output as UTF-8, then the console OEM code page, then cp1252",
    )
)


def _no_window_spawn_kwargs(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_os_text

    return windows_os_text.wrap_spawn_kwargs(original)


register(
    Patch(
        _PROC,
        "spawn_kwargs",
        _no_window_spawn_kwargs,
        "5072bb17ebdafe15",
        "give run_isolated children a hidden console so a CLI cannot retitle the host's tab",
    )
)


def _runner_spawn_no_window(original: Any, module: Any) -> Any:
    from omnigent._fork import windows_runner_pool
    from omnigent.inner import windows_os_text

    return windows_os_text.wrap_no_window(windows_runner_pool.wrap_spawn(original, module))


register(
    Patch(
        "omnigent.host.connect",
        "HostProcess._spawn_runner_proc",
        _runner_spawn_no_window,
        "f0a9b369561c2bbf",
        "give spawned runners a hidden console so their children cannot retitle the host's tab",
    )
)
register(
    Patch(
        _WORKSPACE_FS,
        "_cap_file_bytes",
        _cap_file_bytes,
        "1f7a2fb851a4582f",
        "show cp1252 files as text and drop a UTF-8 BOM in the file viewer",
    )
)
register(
    Patch(
        _WORKSPACE_FS,
        "WorkspaceReader.diff",
        _reader_diff,
        "8122598282ee16c6",
        "decode the changed file's after-text as cp1252 instead of U+FFFD; answer 503 "
        "when the session's runner is needed",
    )
)
register(
    Patch(
        _WORKSPACE_FS,
        "WorkspaceReader.changes",
        _reader_changes,
        "6623c646357b3d6a",
        "answer 503 runner_required when the session's runner is needed",
    )
)
for _attr, _factory, _fingerprint in (
    ("_reader", _repository_reader, "bb3c10ce41440fab"),
    ("list_changed_files", _repository_changes, "ca2391390c935be0"),
):
    register(
        Patch(
            _REGISTRY,
            f"MultiRepositoryFilesystemRegistry.{_attr}",
            _factory,
            _fingerprint,
            "tell a missing session runner apart from a repository that git cannot read",
        )
    )
register(
    Patch(
        _REGISTRY,
        "GitFilesystemRegistry.get_baseline",
        _git_baseline,
        "be804a8b33b07a2a",
        "decode a cp1252 file's committed baseline instead of U+FFFD",
    )
)
register(
    Patch(
        _WORKING_COPY,
        "read_base_file",
        _read_base_file,
        "439b7cf29d9584f0",
        "serve cp1252 and BOM-prefixed base blobs as UTF-8 text",
    )
)
register(
    Patch(
        "omnigent.host.git_worktree",
        "_exec_git",
        _exec_git,
        "fef99917977b9aa9",
        "decode git output as UTF-8 so non-ASCII paths survive a cp1252 locale, and "
        "create worktrees with core.longpaths and without git's progress output",
    )
)
register(
    Patch(
        "omnigent.inner.acp_executor",
        "_inline_text_file_data",
        _inline_text_file_data,
        "16b4bc3452f57d07",
        "read cp1252, UTF-16 and BOM-prefixed text attachments without U+FFFD, and JSON, XML "
        "and YAML ones as the text they are",
    )
)
register(
    Patch(
        "omnigent.inner.codex_executor",
        "_to_codex_input_items",
        _to_codex_input_items,
        "adac22bdf06c6235",
        "read cp1252, UTF-16 and BOM-prefixed text attachments without U+FFFD, JSON and "
        "JavaScript ones as text, and name a file that Codex cannot take",
    )
)
register(
    Patch(
        _CODING,
        "Path",
        _coding_path,
        None,
        "let the Read/Write/Edit tools read cp1252 and keep a file's encoding and newlines",
    )
)
