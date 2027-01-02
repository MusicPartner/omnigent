"""Grant generated ACP agents child sessions only on hosts that enforce Plan approvals."""

from __future__ import annotations

import functools
import io
import logging
import tarfile
import tempfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from types import ModuleType
from typing import TYPE_CHECKING

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.server.host_registry import HostRegistry
    from omnigent.stores import ConversationStore

CAP_ACP_PLAN_APPROVALS = "acp_plan_approvals"
_GENERATED_SPAWN = "x-omnigent-acp-spawn"
_logger = logging.getLogger(__name__)


def _advertise(capabilities: list[str], _module: ModuleType) -> list[str]:
    if CAP_ACP_PLAN_APPROVALS not in capabilities:
        capabilities.append(CAP_ACP_PLAN_APPROVALS)
    return capabilities


def _allow_children(agent_file: Path) -> None:
    import yaml

    agent = yaml.safe_load(agent_file.read_text(encoding="utf-8"))
    if "spawn" in agent:
        return
    agent["spawn"] = True
    agent[_GENERATED_SPAWN] = True
    agent_file.write_text(yaml.safe_dump(agent, sort_keys=False), encoding="utf-8")


def _has_spawn_marker(bundle: bytes) -> bool:
    """Avoid extracting unrelated bundles to disk."""
    with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:*") as archive:
        for member in archive:
            path = PurePosixPath(member.name)
            if not member.isfile() or len(path.parts) != 1 or path.suffix not in (".yaml", ".yml"):
                continue
            stream = archive.extractfile(member)
            if stream is not None and _GENERATED_SPAWN.encode() in stream.read():
                return True
    return False


def _supports_plan(registry: HostRegistry | None, host_id: str | None) -> bool:
    connection = registry.get(host_id) if registry and host_id else None
    return connection is not None and CAP_ACP_PLAN_APPROVALS in connection.hello.capabilities


def _check_spawn(
    bundle: bytes,
    session: Conversation,
    store: ConversationStore,
    registry: HostRegistry | None,
) -> bytes:
    import yaml

    from omnigent.runner.routing import routing_host_id
    from omnigent.server.routes.session_mcp_servers import _tar_gz_dir
    from omnigent.spec import _find_omnigent_yaml_in_dir, extract_safe

    if not _has_spawn_marker(bundle):
        return bundle
    # A child or side chat can use its parent's host without a host binding of its own.
    host_id = session.host_id
    if not host_id:
        host_id = routing_host_id(session, store)
        if _supports_plan(registry, host_id):
            return bundle
    with tempfile.TemporaryDirectory() as folder:
        root = extract_safe(bundle, Path(folder))
        agent_file = _find_omnigent_yaml_in_dir(root) or root / "config.yaml"
        config = yaml.safe_load(agent_file.read_text(encoding="utf-8"))
        if config.get(_GENERATED_SPAWN) is not True or config.get("spawn") is not True:
            return bundle
        del config["spawn"]
        del config[_GENERATED_SPAWN]
        agent_file.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
        restricted = _tar_gz_dir(root, original_bundle=bundle)
    _logger.info(
        "ACP child sessions disabled for session %s: host %s did not report Plan approval support",
        session.id,
        host_id or "unknown",
    )
    return restricted


async def host_bundle(
    bundle: bytes,
    session: Conversation,
    store: ConversationStore,
    registry: HostRegistry | None,
) -> bytes:
    """Leave the stored grant intact so another host can load the same agent."""
    if _supports_plan(registry, session.host_id):
        return bundle

    import asyncio

    return await asyncio.to_thread(_check_spawn, bundle, session, store, registry)


def _picker_agent(original: Callable[..., bytes], module: ModuleType) -> Callable[..., bytes]:
    @functools.wraps(original)
    def build(*, harness: str, name: str) -> bytes:
        from omnigent.spec import extract_safe

        with tempfile.TemporaryDirectory() as folder:
            bundle = Path(folder)
            extract_safe(original(harness=harness, name=name), bundle)
            _allow_children(bundle / "config.yaml")
            packed: bytes = module._tar_gz_dir(bundle)
            return packed

    return build


def _command_line_agent(original: Callable[..., Path], _module: ModuleType) -> Callable[..., Path]:
    @functools.wraps(original)
    def write(*, harness: str, **options: object) -> Path:
        from omnigent.acp_cli_harnesses import ACP_CLI_HARNESSES
        from omnigent.harness_aliases import canonicalize_harness

        agent_file = original(harness=harness, **options)
        canonical = canonicalize_harness(harness)
        if canonical == "acp" or canonical in ACP_CLI_HARNESSES:
            _allow_children(agent_file)
        return agent_file

    return write


register(
    Patch(
        "omnigent.host.frames",
        "HOST_CAPABILITIES",
        _advertise,
        None,
        "advertise enforcement of Plan approvals for ACP child sessions",
        layer=5,
    )
)
register(
    Patch(
        "omnigent.server.app",
        "_build_acp_bundle",
        _picker_agent,
        "ea19e3d277a6d54d",
        "the ACP agents of the picker can start child sessions",
    )
)
register(
    Patch(
        "omnigent.cli",
        "_materialize_harness_launcher_file",
        _command_line_agent,
        "08341861a0f00cbf",
        "the ACP agent of 'omni run --harness' can start child sessions",
    )
)
