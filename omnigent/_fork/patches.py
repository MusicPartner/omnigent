"""Central registry of fork wrappers applied to upstream modules after they import.

Topic modules register :class:`Patch` records; :func:`install` hooks the import
system so each patch is applied right after its target module finishes executing.
Install is cheap: factories import their Windows leaves lazily when applied.

Blind spot: only the import hook and :func:`apply_main` patch modules. A module run
as ``python -m`` executes as ``__main__`` and is not patched unless it calls
:func:`apply_main` itself, just before its ``__main__`` guard. A patched module
whose ``main()`` path reaches a patched name must call it (guarded in
``tests/test_fork_patch_guards.py``).
"""

from __future__ import annotations

import contextlib
import functools
import sys
import warnings
from collections.abc import Callable
from importlib import import_module
from threading import Lock
from types import ModuleType
from typing import Any

# Topic modules that call register() at import; each only imports this module.
_TOPICS = (
    "omnigent._fork.windows_shutdown",
    "omnigent._fork.windows_codex",
    "omnigent._fork.windows_cli_text",
    "omnigent._fork.windows_launch",
    "omnigent._fork.windows_terminals",
    "omnigent._fork.windows_prerequisites",
    "omnigent._fork.windows_claude_bridge",
    "omnigent._fork.claude_native_bridge_fixes",
    "omnigent._fork.windows_os_env",
    "omnigent._fork.windows_host_cli",
    "omnigent._fork.windows_host_service",
    "omnigent._fork.windows_runner",
    "omnigent._fork.windows_cursor_bridge",
    "omnigent._fork.copilot_login",
    "omnigent._fork.windows_misc",
    "omnigent._fork.windows_text_encoding",
    "omnigent._fork.windows_links",
    "omnigent._fork.windows_policies",
    "omnigent._fork.push_target",
    "omnigent._fork.windows_path_fixes",
    "omnigent._fork.windows_locks_and_secrets",
    "omnigent._fork.windows_daemon_locks",
    "omnigent._fork.windows_processes",
    "omnigent._fork.picker_agents",
    "omnigent._fork.windows_server_sessions",
    "omnigent._fork.server_sessions",
    "omnigent._fork.codex_sdk_policy",
    "omnigent._fork.acp_copilot_policy",
    "omnigent._fork.copilot_cli",
    "omnigent._fork.copilot_acp_effort",
    "omnigent._fork.copilot_sdk",
    "omnigent._fork.unattended",
    "omnigent._fork.windows_atomic_writes",
    "omnigent._fork.windows_attachments",
    "omnigent._fork.codex_sdk_question",
    "omnigent._fork.acp_question",
    "omnigent._fork.tool_events",
    "omnigent._fork.windows_claude_diagnostics",
    "omnigent._fork.windows_pi_plugin_commands",
    "omnigent._fork.windows_pi_skill_sources",
    "omnigent._fork.windows_harness_cli",
    "omnigent._fork.copilot_harness_install",
    "omnigent._fork.acp_copilot_file_mentions",
    "omnigent._fork.features_command",
    "omnigent._fork.azure_devops_settings",
    "omnigent._fork.server_runner_settings",
    "omnigent._fork.central_settings.host",
    "omnigent._fork.signin_expiry",
    "omnigent._fork.project_connections_topic",
    "omnigent._fork.rotation",
    "omnigent._fork.harness_connections",
    "omnigent._fork.launch_stages",
    "omnigent._fork.process_logging_quiet_http",
    "omnigent._fork.mux_proxies",
    "omnigent._fork.credentials_fail_closed",
    "omnigent._fork.outbound_privacy",
    "omnigent._fork.claude_usage",
    "omnigent._fork.pii_categories",
    "omnigent._fork.windows_copilot_gateway",
    "omnigent._fork.acp_launch_settings",
    "omnigent._fork.harness_startup_copilot",
    "omnigent._fork.host_frames",
    "omnigent._fork.copilot_inventory",
    "omnigent._fork.copilot_account_probe",
    "omnigent._fork.request_secret",
    "omnigent._fork.azure_devops_server",
    "omnigent._fork.azure_devops_mcp",
    "omnigent._fork.azure_devops_cli_login",
    "omnigent._fork.loop_guard_polling",
    "omnigent._fork.claude_resume_transcript",
)
_ORIGINAL_ATTR = "__fork_original__"


def passthrough(original: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap *original* unchanged, for a fingerprinted hook that only acts on one platform.

    Returning *original* itself would leave the patch uninstalled there, and modules that
    import the name would hold a different object than on the patched platform.
    """

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        return original(*args, **kwargs)

    return wrapper


class Patch:
    """One wrapper (or injected name) for one upstream attribute.

    ``fingerprint`` is the expected fingerprint of the ORIGINAL upstream object;
    ``None`` marks a hook that returns the object unchanged, an injected name, or a
    fork-owned object, which changes together with its wrapper.
    ``create=True`` adds a name the upstream module must not define itself.
    Two features that wrap the same attribute each register a patch with their own ``layer``;
    a higher layer wraps the lower ones, and neither feature imports the other.
    """

    __slots__ = ("attr", "create", "factory", "fingerprint", "layer", "module", "reason")

    def __init__(
        self,
        module: str,
        attr: str,
        factory: Callable[[Any, Any], Any],
        fingerprint: str | None,
        reason: str,
        *,
        create: bool = False,
        layer: int = 0,
    ) -> None:
        self.module = module
        self.attr = attr
        self.factory = factory
        self.fingerprint = fingerprint
        self.reason = reason
        self.create = create
        self.layer = layer

    @property
    def key(self) -> str:
        return f"{self.module}:{self.attr}"

    @property
    def layer_key(self) -> str:
        """The key of this one patch: :attr:`key`, plus the layer above the first."""
        return f"{self.key}#{self.layer}" if self.layer else self.key


# Factories can import other targets under Python's per-module import locks.
# Hold this lock only for registry bookkeeping, never while running a factory.
_registry_lock = Lock()
PATCHES: list[Patch] = []
_APPLIED: set[tuple[str, int]] = set()
_CREATED: set[tuple[str, int]] = set()
# create=True patches whose name upstream already defined; CI fails on any entry.
PRE_EXISTING: set[str] = set()
_installed = False


def register(patch: Patch) -> Patch:
    """Add *patch* to :data:`PATCHES` (once per key and layer) and return it.

    Registering the same patch again is a no-op; a different factory for an
    already registered key and layer raises ``ValueError``. The layers of one key
    stand together, lowest first, whichever topic loads first.
    """
    with _registry_lock:
        position = len(PATCHES)
        for index, existing in enumerate(PATCHES):
            if existing.key != patch.key:
                continue
            if existing.layer < patch.layer:
                position = index + 1
                continue
            if existing.layer > patch.layer:
                position = index
                break
            same = existing.factory is patch.factory or (
                existing.factory.__module__ == patch.factory.__module__
                and existing.factory.__qualname__ == patch.factory.__qualname__
            )
            if (
                not same
                or existing.fingerprint != patch.fingerprint
                or existing.create != patch.create
            ):
                raise ValueError(f"conflicting fork patch registration for {patch.layer_key}")
            return existing
        PATCHES.insert(position, patch)
        return patch


def _load_topics() -> None:
    for topic in _TOPICS:
        import_module(topic)


def patches_for(module_name: str) -> list[Patch]:
    """Return the registered patches that target *module_name*."""
    with _registry_lock:
        return [patch for patch in PATCHES if patch.module == module_name]


def _fail(patch: Patch, message: str) -> RuntimeError:
    return RuntimeError(f"fork patch {patch.key} cannot be applied: {message} ({patch.reason})")


def _mark_original(patch: Patch, replacement: Any, wrapped: Any) -> None:
    """Remember the upstream object under *replacement*, also when *wrapped* is a lower layer."""
    original = getattr(wrapped, _ORIGINAL_ATTR, wrapped) if patch.layer else wrapped
    with contextlib.suppress(AttributeError, TypeError):
        setattr(replacement, _ORIGINAL_ATTR, original)


def _apply_one(patch: Patch, module: Any) -> None:
    mark = (patch.layer_key, id(module))
    with _registry_lock:
        if mark in _APPLIED:
            return
        _APPLIED.add(mark)
        created = mark in _CREATED
    try:
        owner: Any = module
        *parents, name = patch.attr.split(".")
        for part in parents:
            try:
                owner = getattr(owner, part)
            except AttributeError:
                raise _fail(patch, f"{patch.module} has no {part!r}") from None
        namespace = vars(owner)
        if patch.create:
            value = patch.factory(None, module)
            # A reload keeps the name this patch created earlier; that is not an upstream clash.
            if name in namespace and not created:
                # Never crash an import: the guard test flags the clash loudly in CI.
                with _registry_lock:
                    PRE_EXISTING.add(patch.key)
                existing = namespace[name]
                same = existing is value
                if not same:
                    with contextlib.suppress(Exception):
                        same = bool(existing == value)
                if not same:
                    warnings.warn(
                        f"fork patch {patch.key}: upstream now defines {name!r}; "
                        f"overriding it ({patch.reason})",
                        RuntimeWarning,
                        stacklevel=2,
                    )
            setattr(owner, name, value)
            with _registry_lock:
                _CREATED.add(mark)
        else:
            if name not in namespace:
                raise _fail(patch, f"{patch.module} no longer defines {patch.attr!r}")
            raw = namespace[name]
            if isinstance(raw, property):
                if raw.fget is None:
                    raise _fail(patch, f"{patch.module}.{patch.attr} has no getter to wrap")
                # Wrap the getter only; the setter, deleter and docstring stay upstream's.
                getter = patch.factory(raw.fget, module)
                if getter is not raw.fget:
                    _mark_original(patch, getter, raw.fget)
                    with contextlib.suppress(AttributeError, TypeError):
                        if getter.__doc__ is None:
                            getter.__doc__ = raw.__doc__
                setattr(owner, name, raw.getter(getter))
                return
            original = raw.__func__ if isinstance(raw, staticmethod | classmethod) else raw
            replacement = patch.factory(original, module)
            if replacement is not original:
                _mark_original(patch, replacement, original)
            if isinstance(raw, staticmethod):
                replacement = staticmethod(replacement)
            elif isinstance(raw, classmethod):
                replacement = classmethod(replacement)
            setattr(owner, name, replacement)
    except BaseException:
        with _registry_lock:
            _APPLIED.discard(mark)
        raise


def apply_to(module: ModuleType, module_name: str | None = None) -> None:
    """Apply every patch registered for *module_name* to *module* (idempotent)."""
    name = module_name or module.__name__
    for patch in patches_for(name):
        _apply_one(patch, module)


def apply_main(module: ModuleType, module_name: str) -> None:
    """Patch *module* when it runs as ``__main__`` (``python -m``), else do nothing."""
    if module.__name__ == "__main__":
        apply_to(module, module_name)


class _PostImportFinder:
    """Meta-path finder that applies patches right after a target module executes."""

    def __init__(self) -> None:
        self._targets: frozenset[str] = frozenset()

    def refresh(self) -> frozenset[str]:
        with _registry_lock:
            self._targets = frozenset(patch.module for patch in PATCHES)
            return self._targets

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> Any:
        if fullname not in self._targets:
            return None
        for finder in sys.meta_path:
            if finder is self:
                continue
            find_spec = getattr(finder, "find_spec", None)
            if find_spec is None:
                continue
            spec = find_spec(fullname, path, target)
            if spec is None:
                continue
            loader = spec.loader
            if getattr(loader, "exec_module", None) is not None:
                spec.loader = _PatchingLoader(loader, fullname)
            return spec
        return None


class _PatchingLoader:
    """Delegating loader; shared loaders (zip, frozen) are never mutated."""

    def __init__(self, loader: Any, fullname: str) -> None:
        self._loader = loader
        self._fullname = fullname

    def __getattr__(self, name: str) -> Any:
        return getattr(self._loader, name)

    def create_module(self, spec: Any) -> Any:
        create_module = getattr(self._loader, "create_module", None)
        return create_module(spec) if create_module is not None else None

    def exec_module(self, module: ModuleType) -> None:
        self._loader.exec_module(module)
        # A reload re-executes into the same module object, so earlier marks are stale.
        module_id = id(module)
        with _registry_lock:
            _APPLIED.difference_update({mark for mark in _APPLIED if mark[1] == module_id})
        apply_to(module, self._fullname)


_finder = _PostImportFinder()


def install() -> None:
    """Hook the import system and patch already-imported targets; idempotent."""
    global _installed
    with _registry_lock:
        if _installed:
            return
        _installed = True
    # The CLI re-runs itself in UTF-8 mode before importing anything heavy.
    from omnigent.windows_utf8_mode import reexec_if_needed

    reexec_if_needed()
    # Before any module derives paths from the temp dir: one spelling for every child.
    from omnigent.windows_paths import normalize_temp_environment

    normalize_temp_environment()
    from omnigent.windows_exec import ignore_current_directory

    ignore_current_directory()
    _load_topics()
    targets = _finder.refresh()
    sys.meta_path.insert(0, _finder)
    for module_name in targets:
        module = sys.modules.get(module_name)
        if module is not None:
            apply_to(module, module_name)


def fingerprint(obj: Any) -> str:
    """Return the 16-hex fingerprint of an upstream object's normalised source.

    Comments and whitespace do not matter: the dedented source is parsed and the
    AST dumped without positions before hashing.
    """
    import ast
    import hashlib
    import inspect
    import textwrap

    raw = obj.__func__ if isinstance(obj, staticmethod | classmethod) else obj
    source = textwrap.dedent(inspect.getsource(raw))
    dump = ast.dump(ast.parse(source), include_attributes=False)
    return hashlib.sha256(dump.encode("utf-8")).hexdigest()[:16]


def original_of(patch: Patch) -> Any:
    """Return the upstream object a patch wraps (imports the module if needed)."""
    module = import_module(patch.module)
    owner: Any = module
    *parents, name = patch.attr.split(".")
    for part in parents:
        owner = getattr(owner, part)
    current = vars(owner)[name]
    if isinstance(current, property):
        current = current.fget
    elif isinstance(current, staticmethod | classmethod):
        current = current.__func__
    return getattr(current, _ORIGINAL_ATTR, current)
