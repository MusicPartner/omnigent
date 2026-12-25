"""A Windows server with spaces on is refused when it builds its space store."""

from __future__ import annotations

from pathlib import Path

import click
import pytest

from omnigent.stores.space_store.local import LocalSpaceStore

pytestmark = pytest.mark.windows_only


@pytest.mark.parametrize(
    ("features", "options", "refused"),
    [
        pytest.param("spaces", {"maintain": True}, True, id="server-with-spaces"),
        pytest.param("spaces", {"maintain": False}, True, id="without-the-first-cleanup"),
        pytest.param("-spaces", {"maintain": False}, False, id="server-without-spaces"),
        pytest.param(
            "spaces", {"maintain": False, "read_only": True}, False, id="identity-migration"
        ),
        # scripts/dump_openapi.py builds the store this way to list its routes.
        pytest.param("-spaces", {}, False, id="route-listing"),
    ],
)
def test_only_a_server_with_spaces_on_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    features: str,
    options: dict[str, bool],
    refused: bool,
) -> None:
    monkeypatch.setenv("OMNIGENT_FEATURES", features)
    root = tmp_path / "spaces"

    if refused:
        with pytest.raises(click.ClickException, match="Spaces needs a Linux or macOS server"):
            LocalSpaceStore(str(root), **options)
        assert not root.exists()
    else:
        LocalSpaceStore(str(root), **options)
