"""Windows sandbox validator tests split from test_validator.py."""

from __future__ import annotations

from omnigent.inner.datamodel import OSEnvSandboxSpec, OSEnvSpec
from omnigent.spec.types import AgentSpec, ExecutorSpec, LLMConfig
from omnigent.spec.validator import validate


def _minimal_spec(**overrides: object) -> AgentSpec:
    """Build a minimal valid AgentSpec with optional overrides.

    Mirrors the parser's consolidation: when ``llm`` is supplied,
    ``executor.model`` and ``executor.connection`` are synced from
    the LLM config so the validator sees the canonical fields.
    """
    defaults: dict[str, object] = {
        "spec_version": 1,
        "executor": ExecutorSpec(config={"harness": "claude-sdk"}),
    }
    defaults.update(overrides)
    # Consolidate llm → executor (same as parser does at load time).
    llm = defaults.get("llm")
    if isinstance(llm, LLMConfig):
        executor = defaults.get("executor")
        if not isinstance(executor, ExecutorSpec):
            executor = ExecutorSpec(config={"harness": "claude-sdk"})
        if executor.model is None and llm.model:
            executor = ExecutorSpec(
                type=executor.type,
                timeout=executor.timeout,
                max_iterations=executor.max_iterations,
                profile=executor.profile,
                config=executor.config,
                model=llm.model,
                connection=llm.connection if executor.connection is None else executor.connection,
                context_window=executor.context_window,
            )
        defaults["executor"] = executor
    return AgentSpec(**defaults)  # type: ignore[arg-type]


def _os_env(**sandbox_kwargs: object) -> OSEnvSpec:
    """Build an OSEnvSpec wrapping an OSEnvSandboxSpec from kwargs."""
    return OSEnvSpec(
        type="caller_process",
        cwd="/tmp/workspace",
        sandbox=OSEnvSandboxSpec(**sandbox_kwargs),  # type: ignore[arg-type]
    )


def test_os_env_windows_jobobject_rejects_network_deny() -> None:
    """Programmatic specs get the same Windows network-deny guard."""
    spec = _minimal_spec(
        os_env=_os_env(
            type="windows_jobobject",
            allow_network=False,
        ),
    )

    result = validate(spec)

    assert not result.valid
    matches = [e for e in result.errors if e.path == "os_env.sandbox.allow_network"]
    assert matches, f"expected allow_network error, got: {result.errors}"
    assert "windows_jobobject" in matches[0].message


def test_os_env_windows_jobobject_rejects_egress_rules() -> None:
    """Validator uses shared capabilities for Windows egress fail-closed policy."""
    spec = _minimal_spec(
        os_env=_os_env(
            type="windows_jobobject",
            egress_rules=["* api.github.com/**"],
        ),
    )

    result = validate(spec)

    assert not result.valid
    matches = [e for e in result.errors if e.path == "os_env.sandbox.egress_rules"]
    assert matches, f"expected egress_rules error, got: {result.errors}"
    assert "windows_jobobject" in matches[0].message
