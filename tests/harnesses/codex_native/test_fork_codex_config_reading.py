"""The person's Codex configuration as Windows editors write it, and as nobody can read it."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from omnigent.harnesses.codex_native import app_server, bridge
from omnigent.inner import codex_executor
from omnigent.runner.native.orchestration import _native_terminal_start_error_payload
from tests.harnesses.codex_native.app_server._support import (
    _disable_codex_startup_rpc,
    _test_app_server,
)

try:
    import tomllib
except ImportError:  # pragma: no cover - Python < 3.11
    import tomli as tomllib  # type: ignore[no-redef]

_MARK = b"\xef\xbb\xbf"
_CONFIG = """\
model = "model-å"
model_provider = "gateway"
[model_providers.gateway]
name = "Gateway"
base_url = "https://gateway.example.com/v1"
[mcp_servers.search]
command = "search"
"""
_SECRET = "private-value"


@pytest.fixture
def person(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The person's own Codex home; both of its files start with the mark."""
    home = tmp_path / "person"
    (home / ".codex").mkdir(parents=True)
    source = home / ".codex"
    (source / "config.toml").write_bytes(_MARK + _CONFIG.encode())
    (source / "work.config.toml").write_bytes(_MARK + b'[mcp_servers.extra]\ncommand = "extra"\n')
    monkeypatch.setenv("CODEX_HOME", str(source))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return source


def _server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str | None = None) -> Any:
    monkeypatch.setattr(app_server, "_codex_cli_version", AsyncMock(return_value=(0, 180, 0)))
    _disable_codex_startup_rpc(monkeypatch)
    server = _test_app_server(tmp_path, tmp_path / "private", tmp_path / "bridge", tmp_path)
    server.config_profile = profile
    return server


@pytest.mark.parametrize("minimal", [False, True])
@pytest.mark.parametrize("profile", [None, "work"])
async def test_a_terminal_starts_with_a_marked_configuration(
    person: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    profile: str | None,
    minimal: bool,
) -> None:
    if minimal:
        monkeypatch.setenv("HARNESS_CODEX_MINIMAL_CONFIG", "true")
    before = {file: file.read_bytes() for file in person.iterdir()}
    server = _server(tmp_path, monkeypatch, profile)

    await server.start()
    await server.close()

    copy = (server.codex_home / "config.toml").read_bytes()
    assert not copy.startswith(_MARK)
    servers = set(tomllib.loads(copy.decode())["mcp_servers"]) - {"omnigent"}
    assert servers == ({"extra"} if profile else set()) | (set() if minimal else {"search"})
    if not minimal:
        assert bridge.read_codex_home_config_model(server.codex_home) == "model-å"
    assert {file: file.read_bytes() for file in person.iterdir()} == before


def test_the_private_configuration_keeps_letters_at_every_start(
    person: Path, tmp_path: Path
) -> None:
    """Meant for a run without UTF-8 mode, as the Windows lane of CI has."""
    (person / "config.toml").write_text(
        'model_reasoning_effort = "hög"\ndeveloper_instructions = "Håll dig kort."\n',
        encoding="utf-8",
    )
    (person / "work.config.toml").write_text('model = "model-å"\n', encoding="utf-8")
    private = tmp_path / "private"
    private.mkdir()
    source = codex_executor._codex_home_config_source_from_env()
    codex_executor._populate_codex_home_config(private, source)

    for profile in ("work", "work", None):
        composed = app_server._materialize_codex_profile_for_start(
            private,
            source,
            profile,
            codex_version=(0, 180, 0),
            agent_instructions="Svara på svenska.",
        )
        app_server._sync_codex_developer_instructions(
            private, "Svara på svenska.", use_current_base=composed
        )

        assert bridge.read_codex_home_config_model(private) == (profile and "model-å")
        assert bridge.read_codex_home_config_effort(private) == "hög"
        told = bridge.read_codex_config_developer_instructions_state_from_home(private)
        assert told.value == "Håll dig kort.\n\nSvara på svenska."


def test_a_marked_copy_of_an_earlier_start_is_read_again(person: Path, tmp_path: Path) -> None:
    private = tmp_path / "private"
    private.mkdir()
    (private / "config.toml").write_bytes(_MARK + b'model = "chosen-in-codex"\n')

    codex_executor._populate_codex_home_config(private, person)

    assert bridge.read_codex_home_config_model(private) == "chosen-in-codex"


def test_every_other_reader_accepts_the_mark(person: Path, tmp_path: Path) -> None:
    from omnigent import install_ledger, mcp_disabled_servers
    from omnigent.host import mcp_inventory
    from omnigent.onboarding import codex_auth_readiness

    config = person / "config.toml"
    unreadable: list[Path] = []
    assert mcp_disabled_servers._read_codex_config(config, unreadable)["mcp_servers"]
    assert not unreadable
    assert [found.summary["name"] for found in mcp_inventory._codex_servers()] == ["search"]
    assert codex_auth_readiness.load_codex_config(config)
    assert app_server._codex_picker_config(
        codex_executor._codex_home_config_source_from_env()
    ) == {"model": "model-å"}
    assert app_server._config_toml_provider_base_url("gateway") == "https://gateway.example.com/v1"

    table = tmp_path / "table.toml"
    table.write_bytes(_MARK + b"[mcp_servers.omnigent]\n")
    assert install_ledger._toml_has_table(table, "mcp_servers.omnigent")


@pytest.mark.parametrize(
    ("content", "where"),
    [
        (f'model = "a"\napi_key = {_SECRET}\n'.encode(), "at line 2"),
        (f'model = "{_SECRET}"\nmodel = "{_SECRET}"\n'.encode(), "config.toml ("),
        # What ``>`` writes in Windows PowerShell 5.
        (b"\xff\xfe" + 'model = "a"\n'.encode("utf-16-le"), "UnicodeDecodeError"),
    ],
    ids=["syntax", "duplicate", "utf-16"],
)
async def test_a_broken_configuration_names_the_file_and_never_its_content(
    person: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    content: bytes,
    where: str,
) -> None:
    (person / "config.toml").write_bytes(content)

    # With and without a terminal; the model list and the titles make a minimal copy.
    with pytest.raises(ValueError) as terminal:
        await _server(tmp_path, monkeypatch).start()
    shown = _native_terminal_start_error_payload(terminal.value, "Codex", session_id="conv_1")
    said = [shown["message"]]
    for minimal in (False, True):
        with pytest.raises(ValueError) as refused:
            codex_executor._populate_codex_home_config(
                tmp_path / f"copy-{minimal}", person, minimal_config=minimal
            )
        said.append(str(refused.value))

    for message in said:
        assert message.startswith("Codex was not started, because it cannot read")
        assert str(Path("~/.codex/config.toml")) in message
        assert str(person.parent) not in message  # it holds the account's name
        assert where in message
        assert _SECRET not in message
        assert "runner log" not in message


def test_a_minimal_copy_keeps_letters_without_utf8_mode(person: Path, tmp_path: Path) -> None:
    content = 'model_provider = "malmö"\n[model_providers."malmö"]\nname = "Malmö"\n'
    (person / "config.toml").write_text(content, encoding="utf-8")
    copy_it = (
        "import sys; from pathlib import Path; from omnigent.inner import codex_executor; "
        "codex_executor._populate_codex_home_config("
        "Path(sys.argv[1]), Path(sys.argv[2]), minimal_config=True)"
    )
    private = tmp_path / "private"
    private.mkdir()

    subprocess.run(
        [sys.executable, "-X", "utf8=0", "-c", copy_it, str(private), str(person)],
        check=True,
        env={**os.environ, "PYTHONUTF8": "0"},
    )

    copied = tomllib.loads((private / "config.toml").read_bytes().decode())
    assert copied["model_providers"] == {"malmö": {"name": "Malmö"}}


def test_the_model_list_keeps_letters_without_utf8_mode(person: Path, tmp_path: Path) -> None:
    content = (
        'model = "gateway-model"\nmodel_catalog_json = "models.json"\n'
        'model_provider = "malmö"\n[model_providers."malmö"]\nname = "Malmö"\n'
    )
    (person / "config.toml").write_text(content, encoding="utf-8")
    (person / "models.json").write_text('{"models": []}', encoding="utf-8")
    probe = (
        "from omnigent.harnesses.codex_native import app_server; "
        "print(ascii(str(app_server._probe_codex_home([]))))"
    )
    private = tmp_path / "private"
    private.mkdir()

    printed = subprocess.run(
        [sys.executable, "-X", "utf8=0", "-c", probe],
        check=True,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PYTHONUTF8": "0",
            "CODEX_HOME": str(person),
            "OMNIGENT_DATA_DIR": str(private),
        },
    ).stdout

    home = Path(ast.literal_eval(printed.strip()))
    assert home.is_relative_to(private)
    copied = tomllib.loads((home / "config.toml").read_bytes().decode())
    assert copied["model_providers"] == {"malmö": {"name": "Malmö"}}


def test_a_start_without_the_persons_configuration_does_not_read_it(
    person: Path, tmp_path: Path
) -> None:
    """A signed session makes its own configuration, so a broken one must not stop it."""
    (person / "config.toml").write_text("invalid = [", encoding="utf-8")
    private = tmp_path / "private"

    codex_executor._populate_codex_home_config(private, person, include_credentials=False)

    assert not (private / "config.toml").exists()
