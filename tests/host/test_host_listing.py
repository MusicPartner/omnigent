from __future__ import annotations

from types import SimpleNamespace

import pytest

from omnigent.host import host_listing
from omnigent.host.frames import HostListDirFrame


def test_is_untraversable_junction_false_when_not_junction(monkeypatch) -> None:
    called = {"scandir": 0}

    monkeypatch.setattr(host_listing.os.path, "isjunction", lambda _path: False)

    def _scandir(_path: str):
        called["scandir"] += 1
        raise AssertionError("scandir should not be called for non-junction paths")

    monkeypatch.setattr(host_listing.os, "scandir", _scandir)

    assert host_listing.is_untraversable_junction("C:/repo") is False
    assert called["scandir"] == 0


def test_is_untraversable_junction_false_when_traversable(monkeypatch) -> None:
    monkeypatch.setattr(host_listing.os.path, "isjunction", lambda _path: True)

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(host_listing.os, "scandir", lambda _path: _Ctx())

    assert host_listing.is_untraversable_junction("C:/repo") is False


def test_is_untraversable_junction_true_on_permission_error(monkeypatch) -> None:
    monkeypatch.setattr(host_listing.os.path, "isjunction", lambda _path: True)

    def _scandir(_path: str):
        raise PermissionError("denied")

    monkeypatch.setattr(host_listing.os, "scandir", _scandir)

    assert host_listing.is_untraversable_junction("C:/repo") is True


def test_host_native_path_normalizes_absolute_paths(tmp_path) -> None:
    path = f"{tmp_path}/subdir/../child"
    assert host_listing.host_native_path(path) == str(tmp_path / "child")


@pytest.mark.windows_only
def test_host_native_path_keeps_an_upper_case_drive_on_rooted_paths() -> None:
    # Listing "/" on Windows yields rooted paths without a drive; the picker needs one.
    native = host_listing.host_native_path("/Users/alice")
    assert native[1:] == r":\Users\alice"
    assert native[0].isupper()


def _list_dir_module() -> SimpleNamespace:
    return SimpleNamespace(
        HostListDirEntry=lambda **fields: SimpleNamespace(**fields),
        _paginate_list_dir=lambda **page: page,
    )


def test_windows_root_lists_drives(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host_listing, "IS_WINDOWS", True)
    monkeypatch.setattr(host_listing.os, "listdrives", lambda: ["C:\\", "E:\\"], raising=False)
    monkeypatch.setattr(host_listing.os.path, "isdir", lambda drive: drive == "C:\\")
    handler = host_listing.wrap_handle_list_dir(_list_dir_module(), lambda *_: "upstream")
    frame = SimpleNamespace(path="/", request_id="r1", limit=50, after=None, before=None)

    page = handler(object(), frame)

    assert [(entry.name, entry.path, entry.type) for entry in page["entries"]] == [
        ("C:\\", "C:\\", "directory")
    ]
    assert page["request_id"] == "r1"


def test_posix_listings_use_the_upstream_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host_listing, "IS_WINDOWS", False)
    handler = host_listing.wrap_handle_list_dir(_list_dir_module(), lambda *_: "upstream")
    frame = HostListDirFrame(request_id="r1", path="/")

    assert handler(object(), frame) == "upstream"


def test_windows_listing_requests_the_native_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host_listing, "IS_WINDOWS", True)
    monkeypatch.setattr(host_listing, "host_native_path", lambda path: f"native:{path}")
    seen: list[HostListDirFrame] = []
    handler = host_listing.wrap_handle_list_dir(
        _list_dir_module(), lambda _self, frame: seen.append(frame)
    )

    handler(object(), HostListDirFrame(request_id="r1", path="C:/Users", limit=5))
    handler(object(), HostListDirFrame(request_id="r2", path=""))

    assert [(frame.path, frame.limit) for frame in seen] == [("native:C:/Users", 5), ("", 20)]


def test_paginate_leaves_out_untraversable_junction_directories(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(host_listing, "is_untraversable_junction", lambda path: path == "blocked")
    paginate = host_listing.wrap_paginate_list_dir(lambda **page: page)
    entries = [
        SimpleNamespace(path="blocked", type="directory"),
        SimpleNamespace(path="open", type="directory"),
        SimpleNamespace(path="blocked", type="file"),
    ]

    page = paginate(entries=entries, request_id="r1", limit=1, after=None, before=None)

    assert [(entry.path, entry.type) for entry in page["entries"]] == [
        ("open", "directory"),
        ("blocked", "file"),
    ]
    assert page["limit"] == 1
