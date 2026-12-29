"""Report an ACP agent as ready only when its program is on the host.

Upstream reduces every ``acp:<slug>`` to ``acp``, which is ready once any agent is configured.
The host's side lives in ``omnigent/onboarding/fork_acp_readiness.py``, the server's in
``omnigent/server/fork_acp_launch_harness.py``.
"""

from __future__ import annotations

import functools
from typing import Any

from omnigent._fork.patches import Patch, register

_READINESS = "omnigent.onboarding.harness_readiness"


def _configured_map(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def configured_harness_map() -> dict[str, Any]:
        from omnigent.onboarding.fork_acp_readiness import ACP_PREFIX, acp_availability

        return {
            harness: acp_availability(harness) if harness.startswith(ACP_PREFIX) else state
            for harness, state in original().items()
        }

    return configured_harness_map


def _is_configured(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def harness_is_configured(harness: str) -> bool:
        from omnigent.onboarding.fork_acp_readiness import (
            ACP_PREFIX,
            acp_availability,
            can_start,
        )

        # Must agree with the map: a True against its "binary-missing" makes the host
        # repeat the full probe every few seconds.
        if harness.startswith(ACP_PREFIX):
            return can_start(acp_availability(harness))
        return original(harness)

    return harness_is_configured


def _missing_cli(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def missing_harness_cli(harness: str, timeout: float | None = None) -> Any:
        from omnigent.onboarding.fork_acp_readiness import ACP_PREFIX, missing_acp_program

        if harness.startswith(ACP_PREFIX):
            return missing_acp_program(harness)
        return original(harness, timeout)

    return missing_harness_cli


def _setup_hint(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def harness_setup_hint(harness: str | None) -> str:
        from omnigent.onboarding.fork_acp_readiness import ACP_PREFIX, acp_start

        if not harness or not harness.startswith(ACP_PREFIX):
            return original(harness)
        start = acp_start(harness)
        # No reason and not merely missing: the config holds no such agent any more.
        if start.reason is None and start.state is False:
            return (
                "that host has no such ACP agent: add it again under Settings > Harnesses, "
                "or start a new chat with another agent"
            )
        return start.reason or original(harness)

    return harness_setup_hint


def _spec_harness(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def spec_harness(spec: Any) -> str | None:
        from omnigent.acp_builtin_agents import UnnamedAcp

        harness = original(spec)
        if harness != "acp" and not (harness or "").startswith("acp:"):
            return harness
        # An agent with its command in the spec is not the host's entry of the same name.
        if "acp_agent" in spec.executor.config:
            return "acp"
        return UnnamedAcp(harness) if harness == "acp" else harness

    return spec_harness


def _admit_launch(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    async def admit_launch(self: Any, conn: Any, session_id: str, **kwargs: Any) -> None:
        from omnigent.server.fork_acp_launch_harness import remember_launch

        await remember_launch(session_id, conn.hello.configured_harnesses)
        await original(self, conn, session_id, **kwargs)

    return admit_launch


def _encode_launch(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def encode_host_frame(frame: Any) -> str:
        if isinstance(frame, module.HostLaunchRunnerFrame):
            from omnigent.server.fork_acp_launch_harness import with_full_id

            frame = with_full_id(frame)
        return original(frame)

    return encode_host_frame


def _resolve_launch_harness(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def resolve_launch_harness(agent: Any, harness_override: str | None, spec: Any) -> str | None:
        from omnigent.server.fork_acp_launch_harness import keep_full_id

        return keep_full_id(original(agent, harness_override, spec), spec, harness_override)

    return resolve_launch_harness


def _validate_create(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    async def validate_create_harness_readiness(*, harness: str | None, **kwargs: Any) -> None:
        from omnigent.server.fork_acp_launch_harness import create_check_id

        await original(harness=create_check_id(harness), **kwargs)

    return validate_create_harness_readiness


def _reported_availability(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def reported_harness_availability(harness: Any, readiness: Any) -> Any:
        from omnigent.server.fork_acp_launch_harness import slug_readiness, unnamed_refusal

        if reason := unnamed_refusal(harness, readiness):
            return False, reason
        return original(harness, slug_readiness(harness, readiness))

    return reported_harness_availability


register(
    Patch(
        _READINESS,
        "configured_harness_map",
        _configured_map,
        "f65ba8eda3db5e8b",
        "report an ACP agent whose program is missing as binary-missing",
    )
)
register(
    Patch(
        _READINESS,
        "harness_is_configured",
        _is_configured,
        "979d741ab8bc4909",
        "refuse to launch an ACP agent whose program is missing",
    )
)
register(
    Patch(
        "omnigent.onboarding.harness_install",
        "missing_harness_cli",
        _missing_cli,
        "4d407fade7066381",
        "refuse a missing ACP program also where an inference binding skips the readiness check",
    )
)
register(
    Patch(
        "omnigent.onboarding.harness_install",
        "harness_setup_hint",
        _setup_hint,
        "6196f7ce55ffbb31",
        "say why an ACP agent cannot start instead of suggesting omni setup",
        layer=1,
    )
)
register(
    Patch(
        "omnigent.models.model_catalog",
        "spec_harness",
        _spec_harness,
        "579bc8fb00f45208",
        "check an ACP agent embedded in the spec as acp, on an upload and a sub-agent dispatch",
    )
)
register(
    Patch(
        "omnigent.server.host_registry",
        "HostRegistry.admit_launch",
        _admit_launch,
        "8d487f4648abce17",
        "read the launching session's ACP agent off the event loop",
        layer=1,
    )
)
register(
    Patch(
        "omnigent.host.frames",
        "encode_host_frame",
        _encode_launch,
        "3b6192a395b03aac",
        "name the ACP agent in the launch frame, so the host checks that agent",
        layer=2,
    )
)
register(
    Patch(
        "omnigent.server.launch_resolver",
        "resolve_launch_harness",
        _resolve_launch_harness,
        "d8c43464850f3c0b",
        "keep the slug a declared ACP harness loses for the create check",
    )
)
register(
    Patch(
        "omnigent.server.routes._session_harness_readiness",
        "validate_create_harness_readiness",
        _validate_create,
        "51f6393fb4598a2b",
        "check the session's own ACP agent before it is created",
    )
)
register(
    Patch(
        "omnigent.harness_availability",
        "reported_harness_availability",
        _reported_availability,
        "bc3c1b87bc72f539",
        "read the state a host reports for the ACP agent itself",
    )
)
