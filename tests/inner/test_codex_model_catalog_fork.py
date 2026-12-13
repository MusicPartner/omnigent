"""Fork-owned tests for codex_model_catalog, kept out of the upstream test file."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnigent.inner import codex_executor
from omnigent.inner.codex_executor import (
    write_codex_model_catalog,
    write_required_brokered_model_catalog,
)
from tests.inner.test_codex_model_catalog import _catalog


def test_a_probe_without_stdout_keeps_the_bundled_catalog(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A probe whose captured stdout is ``None`` keeps codex's bundled catalog."""

    class _Completed:
        returncode = 0
        stderr = ""
        stdout = None

    monkeypatch.setattr(codex_executor, "_MODEL_CATALOG_CACHE", {})
    monkeypatch.setattr(codex_executor, "_MODEL_CATALOG_FAILURES", {})
    monkeypatch.setattr(codex_executor._proc, "run_isolated", lambda *a, **k: _Completed())

    assert codex_executor.read_codex_model_catalog("/bin/codex", tmp_path) is None
    written = write_codex_model_catalog(tmp_path, codex_path="/bin/codex", source_home=tmp_path)
    assert written is None
    assert not (tmp_path / "model_catalog.json").exists()


@pytest.mark.posix_only
def test_required_brokered_catalog_files_are_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Completed:
        returncode = 0
        stdout = json.dumps(_catalog()).encode()
        stderr = b""

    monkeypatch.setattr(codex_executor.subprocess, "run", lambda *a, **k: _Completed())

    catalog_path = write_required_brokered_model_catalog(tmp_path, codex_path="/bin/codex")

    assert tmp_path.stat().st_mode & 0o777 == 0o700
    assert catalog_path.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "config.toml").stat().st_mode & 0o777 == 0o600


def test_required_brokered_catalog_is_bundled_and_credential_free(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    class _Completed:
        returncode = 0
        stdout = json.dumps(_catalog()).encode()
        stderr = b""

    def _run(argv: list[str], **kwargs: object) -> _Completed:
        captured["argv"] = argv
        captured.update(kwargs)
        return _Completed()

    monkeypatch.setattr(codex_executor.subprocess, "run", _run)

    catalog_path = write_required_brokered_model_catalog(tmp_path, codex_path="/bin/codex")

    assert captured["argv"] == ["/bin/codex", "debug", "models", "--bundled"]
    assert captured["timeout"] == 10.0
    assert captured["check"] is False
    env = captured["env"]
    assert isinstance(env, dict)
    assert env["HOME"] == str(tmp_path)
    assert env["CODEX_HOME"] == str(tmp_path)
    assert "DATABRICKS_TOKEN" not in env
    assert "OPENAI_API_KEY" not in env
    assert "HTTP_PROXY" not in env
    assert "HTTPS_PROXY" not in env
    assert json.loads(catalog_path.read_text()) == _catalog()

    import tomllib

    config = tomllib.loads((tmp_path / "config.toml").read_text())
    assert config["model_catalog_json"] == str(catalog_path)
