"""Central registry of fork wrappers applied to upstream modules after they import.

Topic modules register :class:`Patch` records; :func:`install` hooks the import
system so each patch is applied right after its target module finishes executing.
Install is cheap: factories import their Windows leaves lazily when applied.
"""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Callable
from importlib import import_module
from types import ModuleType
from typing import Any

# Topic modules that call register() at import; each only imports this module.
_TOPICS = (
    "omnigent._fork.windows_shutdown",
    "omnigent._fork.windows_codex",
    "omnigent._fork.windows_cli_text",
    "omnigent._fork.windows_launch",
    "omnigent._fork.windows_terminals",
    "omnigent._fork.windows_claude_bridge",
    "omnigent._fork.windows_os_env",
    "omnigent._fork.windows_host_cli",
    "omnigent._fork.windows_runner",
    "omnigent._fork.windows_harness_codex",
    "omnigent._fork.windows_harness_misc",
    "omnigent._fork.windows_misc",
)
_ORIGINAL_ATTR = "__fork_original__"


class Patch:
    """One wrapper (or injected name) for one upstream attribute.

    ``fingerprint`` is the expected fingerprint of the ORIGINAL upstream object;
    ``None`` marks a hook that returns the object unchanged or an injected name.
    ``create=True`` adds a name the upstream module must not define itself.
    """

    __slots__ = ("attr", "create", "factory", "fingerprint", "module", "reason")

    def __init__(
        self,
        module: str,
        attr: str,
        factory: Callable[[Any, Any], Any],
        fingerprint: str | None,
        reason: str,
        *,
        create: bool = False,
    ) -> None:
        self.module = module
        self.attr = attr
        self.factory = factory
        self.fingerprint = fingerprint
        self.reason = reason
        self.create = create

    @property
    def key(self) -> str:
        return f"{self.module}:{self.attr}"


PATCHES: list[Patch] = []
_APPLIED: set[tuple[str, int]] = set()
_installed = False


def register(patch: Patch) -> Patch:
    """Add *patch* to :data:`PATCHES` (once per key) and return it."""
    if all(existing.key != patch.key for existing in PATCHES):
        PATCHES.append(patch)
    return patch


def _load_topics() -> None:
    for topic in _TOPICS:
        import_module(topic)


def patches_for(module_name: str) -> list[Patch]:
    """Return the registered patches that target *module_name*."""
    return [patch for patch in PATCHES if patch.module == module_name]


def _fail(patch: Patch, message: str) -> RuntimeError:
    return RuntimeError(f"fork patch {patch.key} cannot be applied: {message} ({patch.reason})")


def _apply_one(patch: Patch, module: Any) -> None:
    if (patch.key, id(module)) in _APPLIED:
        return
    owner: Any = module
    *parents, name = patch.attr.split(".")
    for part in parents:
        try:
            owner = getattr(owner, part)
        except AttributeError:
            raise _fail(patch, f"{patch.module} has no {part!r}") from None
    namespace = vars(owner)
    if patch.create:
        if name in namespace:
            raise _fail(patch, f"upstream now defines {name!r}; drop this injection")
        setattr(owner, name, patch.factory(None, module))
    else:
        if name not in namespace:
            raise _fail(patch, f"{patch.module} no longer defines {patch.attr!r}")
        raw = namespace[name]
        original = raw.__func__ if isinstance(raw, staticmethod | classmethod) else raw
        replacement = patch.factory(original, module)
        if replacement is not original:
            with contextlib.suppress(AttributeError, TypeError):
                setattr(replacement, _ORIGINAL_ATTR, original)
        if isinstance(raw, staticmethod):
            replacement = staticmethod(replacement)
        elif isinstance(raw, classmethod):
            replacement = classmethod(replacement)
        setattr(owner, name, replacement)
    _APPLIED.add((patch.key, id(module)))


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

    def refresh(self) -> None:
        self._targets = frozenset(patch.module for patch in PATCHES)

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
            exec_module = getattr(loader, "exec_module", None)
            if exec_module is not None:
                spec.loader = _hook_loader(loader, exec_module, fullname)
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
        apply_to(module, self._fullname)


def _hook_loader(loader: Any, exec_module: Callable[[ModuleType], None], fullname: str) -> Any:
    del exec_module  # the proxy calls the loader's own exec_module
    return _PatchingLoader(loader, fullname)


_finder = _PostImportFinder()


def install() -> None:
    """Hook the import system and patch already-imported targets; idempotent."""
    global _installed
    if _installed:
        return
    _installed = True
    _load_topics()
    _finder.refresh()
    sys.meta_path.insert(0, _finder)
    for module_name in {patch.module for patch in PATCHES}:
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
    if isinstance(current, staticmethod | classmethod):
        current = current.__func__
    return getattr(current, _ORIGINAL_ATTR, current)
