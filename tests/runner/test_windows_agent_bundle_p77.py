"""Regression coverage for malformed local agent configs."""

from pathlib import Path

from omnigent.runner.windows_agent_bundle import scan_local_agent_configs


def test_scan_skips_invalid_utf8(tmp_path: Path) -> None:
    configs = tmp_path / "agent-configs"
    configs.mkdir()
    (configs / "invalid.yaml").write_bytes(b"name: \xff\n")
    valid = configs / "valid.yaml"
    valid.write_bytes("name: helper\ndescription: H\u00e9llo\n".encode())

    assert scan_local_agent_configs(configs) == [
        {"name": "helper", "path": str(valid), "description": "H\u00e9llo"}
    ]
