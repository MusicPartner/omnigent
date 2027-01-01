"""ACP agents that Omnigent sets up itself can start child sessions, as the native agents can.

Claude Code, Codex and GitHub Copilot in the terminal have ``spawn: true`` in the agent file that
Omnigent writes for them. Upstream's two writers for ACP agents leave it out, so those agents got
no ``sys_session_create``, ``sys_session_send`` and ``sys_session_close``. An agent file that a
person wrote does not come by here and keeps what it says.
"""

from __future__ import annotations

import functools
import tempfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

from omnigent._fork.patches import Patch, register


def _allow_children(agent_file: Path) -> None:
    import yaml

    agent = yaml.safe_load(agent_file.read_text(encoding="utf-8"))
    agent.setdefault("spawn", True)
    agent_file.write_text(yaml.safe_dump(agent, sort_keys=False), encoding="utf-8")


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
