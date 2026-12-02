"""Drift guards for the central fork patch registry (omnigent/_fork/)."""

from __future__ import annotations

import importlib
import re
import sys
from pathlib import Path

import pytest

from omnigent._fork import patches

patches.install()

_ALL = list(patches.PATCHES)
_GUARDED = [patch for patch in _ALL if patch.fingerprint is not None]
_ROOT = Path(__file__).resolve().parents[1]


def _ids(items: list[patches.Patch]) -> list[str]:
    return [patch.key for patch in items]


@pytest.mark.parametrize("patch", _GUARDED, ids=_ids(_GUARDED))
def test_upstream_fingerprint_matches(patch: patches.Patch) -> None:
    current = patches.fingerprint(patches.original_of(patch))
    assert current == patch.fingerprint, (
        f"upstream changed {patch.module}.{patch.attr}; review the wrapper "
        f"({patch.reason}) in its omnigent/_fork topic module and update the "
        f"fingerprint to {current} (dev/fork/print_patch_fingerprints.py)"
    )


@pytest.mark.parametrize("patch", _ALL, ids=_ids(_ALL))
def test_patch_is_installed(patch: patches.Patch) -> None:
    module = importlib.import_module(patch.module)
    owner = module
    *parents, name = patch.attr.split(".")
    for part in parents:
        owner = getattr(owner, part)
    assert name in vars(owner)
    if patch.fingerprint is not None:
        current = vars(owner)[name]
        current = getattr(current, "__func__", current)
        assert hasattr(current, patches._ORIGINAL_ATTR), f"{patch.key} is not wrapped"
    assert any(key == patch.key for key, _ in patches._APPLIED)


@pytest.mark.parametrize("patch", _GUARDED, ids=_ids(_GUARDED))
def test_no_second_rebinding_in_upstream_file(patch: patches.Patch) -> None:
    source = Path(sys.modules[patch.module].__file__ or "").read_text(encoding="utf-8")
    pattern = rf"^{re.escape(patch.attr)}\s*=[^=]"
    assert not re.search(pattern, source, re.MULTILINE), (
        f"{patch.module} rebinds {patch.attr} itself; the registry is the only seam"
    )
    if "." not in patch.attr:
        decorated = rf"^@\w+(\.\w+)*\n(async )?def {re.escape(patch.attr)}\("
        assert not re.search(decorated, source, re.MULTILINE)


def test_install_is_idempotent() -> None:
    before = list(sys.meta_path)
    patches.install()
    assert sys.meta_path == before


def test_apply_to_is_idempotent_on_the_patched_module() -> None:
    module = importlib.import_module("omnigent.update_check")
    wrapped = module._pip_invocation
    patches.apply_to(module)
    assert module._pip_invocation is wrapped


def test_missing_attribute_fails_loudly() -> None:
    patch = patches.Patch("omnigent._fork", "no_such_name", lambda o, m: o, "x", "test")
    with pytest.raises(RuntimeError, match="no_such_name"):
        patches._apply_one(patch, importlib.import_module("omnigent._fork"))


_IMPORTERS = (
    "omnigent.inner.pi_executor",
    "omnigent.inner.terminal",
    "omnigent.inner.claude_sdk_executor",
    "omnigent.terminals.backend",
    "omnigent.terminals.registry",
    "omnigent.runner.native.orchestration",
    "omnigent.harnesses.codex_native.main",
    "omnigent.spec.codex_plugin_skills",
    "omnigent.host.maintenance",
    "omnigent.models.model_catalog",
)


def test_no_import_time_capture_of_an_unpatched_original() -> None:
    """A module that did ``from target import name`` must hold the wrapper, not the original."""
    for name in _IMPORTERS:
        importlib.import_module(name)
    stale: list[str] = []
    for patch in _GUARDED:
        original = patches.original_of(patch)
        # Names the target merely re-exports keep their pre-existing per-module behaviour.
        if "." in patch.attr or getattr(original, "__module__", None) != patch.module:
            continue
        for module_name, module in list(sys.modules.items()):
            if module_name.startswith("omnigent.") and vars(module).get(patch.attr) is original:
                stale.append(f"{module_name}.{patch.attr}")
    assert not stale, f"captured the unpatched original: {stale}"
