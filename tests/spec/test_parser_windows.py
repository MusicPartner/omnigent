"""Windows sandbox parser tests split from test_parser.py."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnigent.errors import OmnigentError
from omnigent.spec.parser import parse


@pytest.fixture(autouse=True)
def _clean_container_runtime_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure OMNIGENT_CONTAINER_RUNTIME never leaks from the host environment."""
    monkeypatch.delenv("OMNIGENT_CONTAINER_RUNTIME", raising=False)


def test_parse_windows_jobobject_rejects_network_deny(tmp_path: Path) -> None:
    config = {
        "spec_version": 1,
        "name": "windows-network-deny",
        "os_env": {
            "type": "caller_process",
            "sandbox": {"type": "windows_jobobject", "allow_network": False},
        },
    }
    (tmp_path / "config.yaml").write_text(yaml.dump(config))
    with pytest.raises(OmnigentError, match=r"windows_jobobject"):
        parse(tmp_path)


def test_parse_windows_jobobject_rejects_egress_rules(tmp_path: Path) -> None:
    config = {
        "spec_version": 1,
        "name": "windows-egress-rules",
        "os_env": {
            "type": "caller_process",
            "sandbox": {
                "type": "windows_jobobject",
                "egress_rules": ["* api.github.com/**"],
            },
        },
    }
    (tmp_path / "config.yaml").write_text(yaml.dump(config))
    with pytest.raises(OmnigentError, match=r"windows_jobobject"):
        parse(tmp_path)
