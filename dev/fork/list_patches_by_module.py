"""List every fork patch grouped by upstream module.

Use it when resolving an upstream merge: find the module upstream changed, and see
which topic file wraps which of its names, in apply order. Nothing is committed; the
listing is printed, or written to the path given on the command line.

    uv run --no-sync python dev/fork/list_patches_by_module.py
    uv run --no-sync python dev/fork/list_patches_by_module.py <output-path>
"""

from __future__ import annotations

import sys
from pathlib import Path

from omnigent._fork import patches

_HEADER = """\
# Fork patches by target module

Within a module, patches apply in the order listed. The topic is the `omnigent/_fork/`
file that registers the patch. **Replaces**: the wrapper does the target's work itself,
everywhere or on Windows, so upstream's changes to it must be carried over by hand.

"""


def _topic(patch: patches.Patch) -> str:
    name = patch.factory.__module__.removeprefix("omnigent._fork.")
    return f"`{name}.py`"


def render() -> str:
    """Return the listing text for the currently registered patches."""
    patches._load_topics()
    by_module: dict[str, list[patches.Patch]] = {}
    for patch in patches.PATCHES:
        by_module.setdefault(patch.module, []).append(patch)
    lines = [_HEADER]
    lines.append(f"{len(patches.PATCHES)} patches on {len(by_module)} upstream modules.\n")
    for module in sorted(by_module):
        lines.append(f"\n## `{module}`\n\n| Name | Topic | Reason |\n| --- | --- | --- |\n")
        for patch in by_module[module]:
            reason = "**Replaces**: " * patch.replaces + patch.reason.replace("|", "\\|")
            lines.append(f"| `{patch.attr}` | {_topic(patch)} | {reason} |\n")
    return "".join(lines)


def main(argv: list[str]) -> int:
    text = render()
    if argv:
        Path(argv[0]).write_text(text, encoding="utf-8", newline="\n")
    else:
        sys.stdout.buffer.write(text.encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
