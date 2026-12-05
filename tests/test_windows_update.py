"""Windows self-upgrade command splitting."""

from __future__ import annotations

from omnigent import windows_update


def test_unsplittable_posix_command_falls_back_to_the_original() -> None:
    seen: list[str] = []
    run = windows_update.wrap_run_upgrade(
        {"IS_WINDOWS": True}, lambda command, *args, **kwargs: seen.append(command) or 0
    )
    command = r'"C:\Program Files\Python\" -m pip install x'
    assert run(command) == 0
    assert seen and "pip" in seen[0]
