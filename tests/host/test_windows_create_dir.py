"""Fork-owned tests: create_dir under a file reports the parent, as on POSIX."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from omnigent.host.windows_create_dir import PARENT_NOT_A_DIRECTORY, wrap_handle_create_dir


class _Result(SimpleNamespace):
    pass


def _handler() -> object:
    def original(self: object, frame: object) -> _Result:
        del self, frame
        return _Result(request_id="r1", status="failed", error="mkdir failed: path not found")

    return wrap_handle_create_dir(original)


def test_a_file_in_the_parent_path_is_reported_like_posix(tmp_path: Path) -> None:
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    frame = SimpleNamespace(request_id="r1", path=str(blocker / "child" / "grandchild"))

    result = _handler()(None, frame)

    assert (result.status, result.error) == ("ok", PARENT_NOT_A_DIRECTORY)


def test_other_failures_are_left_alone(tmp_path: Path) -> None:
    frame = SimpleNamespace(request_id="r1", path=str(tmp_path / "missing" / "child"))

    result = _handler()(None, frame)

    assert (result.status, result.error) == ("failed", "mkdir failed: path not found")
