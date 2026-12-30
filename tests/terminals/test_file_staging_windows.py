"""Staging terminal files on Windows: junctions never followed, owner-only, created exclusively."""

from __future__ import annotations

import base64
import ctypes
import logging
import os
import subprocess
from pathlib import Path

import pytest

from omnigent.terminals.file_staging import (
    STAGING_DIRNAME,
    StagingRefused,
    check_staging_anchor,
)
from tests._helpers.windows_reparse_points import convert_to_junction, short_name
from tests.terminals.test_file_staging import (
    KEY,
    _area,
    _files_below,
    _no_rmtree,  # noqa: F401 - a fixture
    _race,
    _staging,
    anchor,  # noqa: F401 - a fixture
    outside,  # noqa: F401 - a fixture
)

pytestmark = pytest.mark.skipif(os.name != "nt", reason="NTFS handles, junctions and DACLs")

_EVERYONE = "*S-1-1-0"


def _junction(link: Path, target: Path) -> None:
    import _winapi

    _winapi.CreateJunction(str(target), str(link))


def _grant_everyone(directory: Path, rights: str) -> None:
    """Grant Everyone *rights* (``"RX"`` or ``"M"``) on *directory*, inherited by what it holds."""
    subprocess.run(
        ["icacls", str(directory), "/grant", f"{_EVERYONE}:(OI)(CI){rights}"],
        check=True,
        capture_output=True,
    )


def _dacl(path: Path) -> str:
    """The DACL of *path* in SDDL, e.g. ``"D:P(A;;FA;;;SY)"``."""
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    descriptor, text = ctypes.c_void_p(), ctypes.c_wchar_p()
    dacl_information = 4
    error = advapi32.GetNamedSecurityInfoW(
        str(path), 1, dacl_information, None, None, None, None, ctypes.byref(descriptor)
    )
    assert error == 0, error
    try:
        assert advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            descriptor, 1, dacl_information, ctypes.byref(text), None
        )
        sddl = text.value or ""
        kernel32.LocalFree(ctypes.cast(text, ctypes.c_void_p))
        return sddl
    finally:
        kernel32.LocalFree(descriptor)


# The web terminal types a staged path bare when every character is literal, else quoted.
@pytest.mark.parametrize(
    ("name", "typed"),
    [
        ("shot.png", "{}"),
        ("my shot.png", '"{}"'),
        ("R&D o'brien.png", '"{}"'),
        ("räksmörgås.png", '"{}"'),
    ],
)
def test_a_dropped_name_is_one_powershell_argument(
    anchor: Path,  # noqa: F811
    name: str,
    typed: str,
) -> None:
    path = _staging().stage(_area(anchor), name, b"png")
    assert path.name == name
    script = (
        "function one { if ($args.Count -eq 1 -and (Test-Path -LiteralPath $args[0])) "
        f"{{ exit 0 }}; exit 1 }}\none {typed.format(path)}"
    )
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        check=True,
        capture_output=True,
        timeout=60,
    )


def test_stages_an_owner_only_file_and_removes_it(anchor: Path) -> None:  # noqa: F811
    # Everyone may read the anchor and what inherits from it; staging must not inherit that.
    _grant_everyone(anchor, "RX")
    staging = _staging()

    path = staging.stage(_area(anchor), "shot one.png", b"png")

    assert path.read_bytes() == b"png"
    assert path.parent.parent == anchor / STAGING_DIRNAME / KEY
    for entry in (path, path.parent, path.parent.parent, path.parent.parent.parent):
        dacl = _dacl(entry)
        # Protected from inheritance, with one grant each for the user and SYSTEM.
        assert dacl.startswith("D:P"), dacl
        assert dacl.count("(A;") == 2 and ";;;SY)" in dacl and ";;;WD)" not in dacl, dacl

    staging.remove(_area(anchor))

    assert not (anchor / STAGING_DIRNAME).exists()


def test_refuses_an_anchor_others_can_write(anchor: Path) -> None:  # noqa: F811
    _grant_everyone(anchor, "M")

    with pytest.raises(StagingRefused) as refused:
        _staging().stage(_area(anchor), "a.png", b"x")

    assert refused.value.code == "unsafe_anchor"
    assert not (anchor / STAGING_DIRNAME).exists()


def test_refuses_a_lower_level_others_can_read(anchor: Path) -> None:  # noqa: F811
    _grant_everyone(anchor, "RX")
    (anchor / STAGING_DIRNAME).mkdir()

    with pytest.raises(StagingRefused) as refused:
        _staging().stage(_area(anchor), "a.png", b"x")

    assert refused.value.code == "unsafe_anchor"


def test_refuses_a_junction_anchor(tmp_path: Path, outside: Path) -> None:  # noqa: F811
    link = tmp_path / "link"
    _junction(link, outside)

    with pytest.raises(StagingRefused) as checked:
        check_staging_anchor(_area(link))
    with pytest.raises(StagingRefused) as refused:
        _staging().stage(_area(link), "a.png", b"x")

    assert (checked.value.code, refused.value.code) == ("unsafe_anchor", "unsafe_anchor")
    assert sorted(os.listdir(outside)) == ["sentinel"]


@pytest.mark.parametrize("level", ["staging", "key"])
def test_refuses_a_level_swapped_for_a_junction(
    anchor: Path,  # noqa: F811
    outside: Path,  # noqa: F811
    level: str,
) -> None:
    staging = _staging()
    key_dir = staging.stage(_area(anchor), "a.png", b"x").parent.parent
    swapped = key_dir if level == "key" else key_dir.parent
    swapped.rename(swapped.with_name("moved"))
    _junction(swapped, outside)

    with pytest.raises(StagingRefused) as refused:
        staging.stage(_area(anchor), "b.png", b"y")

    assert refused.value.code == "unsafe_anchor"
    assert sorted(os.listdir(outside)) == ["sentinel"]


def test_a_held_level_cant_be_moved_aside_during_a_write(
    anchor: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key_dir = anchor / STAGING_DIRNAME / KEY
    errors: list[OSError] = []

    def move() -> None:
        try:
            key_dir.rename(key_dir.with_name("moved"))
        except OSError as exc:
            errors.append(exc)

    _race(monkeypatch, "before-create", move)
    path = _staging().stage(_area(anchor), "a.png", b"x")

    assert len(errors) == 1
    assert path.read_bytes() == b"x"


@pytest.mark.parametrize("step", ["anchor-opened", "before-create"])
def test_a_held_directory_turned_into_a_junction_writes_nothing_outside(
    anchor: Path,  # noqa: F811
    outside: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    def convert() -> None:
        # Only an empty directory converts: the anchor at first, the new drop dir later.
        held = (
            anchor if step == "anchor-opened" else next((anchor / STAGING_DIRNAME / KEY).iterdir())
        )
        convert_to_junction(held, outside)

    _race(monkeypatch, step, convert)
    with pytest.raises(StagingRefused) as refused:
        _staging().stage(_area(anchor), "a.png", b"x")

    assert refused.value.code == "failed"
    assert sorted(os.listdir(outside)) == ["sentinel"]
    if step == "before-create":
        # The failed drop, by then a junction, is removed as itself.
        assert _files_below(anchor) == []
        assert list((anchor / STAGING_DIRNAME / KEY).iterdir()) == []


def test_refuses_when_the_name_appears_before_the_create(
    anchor: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    planted: list[Path] = []

    def plant() -> None:
        planted.append(next((anchor / STAGING_DIRNAME / KEY).iterdir()) / "a.png")
        planted[0].write_bytes(b"planted")

    _race(monkeypatch, "before-create", plant)
    with pytest.raises(StagingRefused) as refused:
        _staging().stage(_area(anchor), "a.png", b"x")

    assert refused.value.code == "changed"
    assert planted[0].read_bytes() == b"planted"


@pytest.mark.parametrize("name", ["a:b.png", "CON.png", "a.png."])
def test_refuses_a_name_windows_would_rewrite(anchor: Path, name: str) -> None:  # noqa: F811
    with pytest.raises(StagingRefused) as refused:
        _staging().stage(_area(anchor), name, b"x")

    assert refused.value.code == "invalid_name"
    assert _files_below(anchor) == []


@pytest.mark.parametrize("swapped", ["entry", "drop", "key"])
def test_removal_removes_a_junction_and_leaves_its_target(
    anchor: Path,  # noqa: F811
    outside: Path,  # noqa: F811
    swapped: str,
) -> None:
    staging = _staging()
    staged = staging.stage(_area(anchor), "a.png", b"x")
    if swapped == "entry":
        _junction(staged.parent / "dir-link", outside)
    else:
        level = staged.parent if swapped == "drop" else staged.parent.parent
        level.rename(anchor / "moved")
        _junction(level, outside)

    staging.remove(_area(anchor))

    assert not (anchor / STAGING_DIRNAME).exists()
    assert sorted(os.listdir(outside)) == ["sentinel"]
    assert (outside / "sentinel").read_text() == "keep"


def test_removal_leaves_a_file_in_use_and_logs_no_name(
    anchor: Path,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    staging = _staging()
    staged = staging.stage(_area(anchor), "secret-name.png", b"x")
    caplog.set_level(logging.DEBUG)

    # Python opens without delete sharing, as a program reading the file does.
    with staged.open("rb"):
        staging.remove(_area(anchor))

    assert staged.exists()
    assert "secret-name" not in caplog.text
    assert "left" in caplog.text


def test_a_level_is_not_opened_by_its_short_name(anchor: Path) -> None:  # noqa: F811
    from omnigent.terminals import windows_file_staging

    anchor_fd = windows_file_staging.open_anchor(anchor)
    try:
        os.close(windows_file_staging.open_level(anchor_fd, "longdirectoryname", create=True))
        short = short_name(anchor / "longdirectoryname")
        if short.lower() == "longdirectoryname":
            pytest.skip("8.3 short names are disabled on this volume")
        with pytest.raises(StagingRefused) as refused:
            windows_file_staging.open_level(anchor_fd, short, create=False)
    finally:
        os.close(anchor_fd)
    assert refused.value.code == "unsafe_anchor"
