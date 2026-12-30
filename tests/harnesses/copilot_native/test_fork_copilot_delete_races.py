"""A link that takes a session folder's place during its removal leads the removal nowhere.

Covers ``omnigent.native.windows_bridge_cleanup``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnigent.harnesses.copilot_native import forwarder
from omnigent.inner.native_attachments import attachment_cache_dir
from omnigent.native import windows_bridge_cleanup as cleanup
from tests._helpers.windows_reparse_points import link_directory

_STATE = forwarder._STATE_FILE


def _folder(path: Path) -> tuple[Path, Path]:
    """A session's folder with a read position, and its attachments."""
    path.mkdir()
    (path / _STATE).write_text("{}", encoding="utf-8")
    cache = attachment_cache_dir(path)
    cache.mkdir(parents=True)
    return path, cache


def _link_after_the_check(
    monkeypatch: pytest.MonkeyPatch, folder: Path, elsewhere: Path, aside: Path
) -> list[bool]:
    """Put a link to *elsewhere* in the place of *folder* right after it was looked at."""
    looks: list[bool] = []
    look = cleanup._is_link

    def look_then_swap(path: Path) -> bool:
        answer = look(path)
        if path == folder and not looks:
            looks.append(answer)
            folder.rename(aside)
            link_directory(folder, elsewhere)
        return answer

    monkeypatch.setattr(cleanup, "_is_link", look_then_swap)
    return looks


@pytest.fixture(autouse=True)
def _data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "data"))


async def test_a_deleted_copilot_session_takes_nothing_of_another_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder, _cache = _folder(tmp_path / "deleted")
    elsewhere, kept = _folder(tmp_path / "other")
    looks = _link_after_the_check(monkeypatch, folder, elsewhere, tmp_path / "aside")

    left = await cleanup.remove_with_retries([folder], remove=cleanup._remove_copilot_bridge_dir)

    assert looks == [False] and left == []
    assert kept.is_dir() and (elsewhere / _STATE).is_file()
    assert not folder.exists()


def test_the_attachments_belong_to_the_folder_that_was_checked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder, cache = _folder(tmp_path / "deleted")
    elsewhere, _kept = _folder(tmp_path / "other")
    _link_after_the_check(monkeypatch, folder, elsewhere, tmp_path / "aside")

    assert cleanup._own_attachments(folder) == cache


def test_the_attachments_of_a_folder_that_is_gone_go_too(tmp_path: Path) -> None:
    cache = attachment_cache_dir(tmp_path / "gone")
    assert cleanup._own_attachments(tmp_path / "gone") == cache
